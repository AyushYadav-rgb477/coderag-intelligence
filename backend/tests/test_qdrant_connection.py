"""Tests for the connection to Qdrant: its time limits, its errors and the secrecy of the key."""

import json
import logging
import socket
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import pytest
from database_helpers import BACKEND
from fake_qdrant import Behavior, FakeQdrant, answer, drip, fake_qdrant
from pydantic import SecretStr
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct

from app.config import Settings
from app.embeddings.model import EmbeddingVersion
from app.indexing.collection import prepare_collection
from app.indexing.qdrant import (
    VectorStoreConfigurationError,
    VectorStoreError,
    VectorStoreTimeoutError,
    VectorStoreUnavailableError,
    check_server,
    connect,
    qdrant_errors,
)

KEY = "key-that-must-stay-secret"
HEAD = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n"


def wait_for_client(connection: socket.socket) -> None:
    """Never answer. Return when the client has closed the connection."""
    while connection.recv(65536):
        pass


def settings_for(port: int, **changes: object) -> Settings:
    settings = Settings(qdrant_port=port, qdrant_api_key=SecretStr(KEY), qdrant_timeout_seconds=1)
    return settings.model_copy(update=changes)


def server_info(version: str) -> bytes:
    return json.dumps({"title": "qdrant", "version": version}).encode()


def request_fails(server: FakeQdrant, error: type[VectorStoreError]) -> str:
    """Send one request, and return the complete error as it would be printed."""
    client = connect(settings_for(server.port))
    with pytest.raises(error) as caught:
        check_server(client)
    assert type(caught.value) is error
    client.close()
    return "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("key", [None, "", " ", "with space", "line\nbreak", "é"])
def test_key_that_is_missing_or_cannot_be_sent(key: str | None) -> None:
    secret = None if key is None else SecretStr(key)
    with pytest.raises(VectorStoreConfigurationError, match="CODERAG_QDRANT_API_KEY") as caught:
        connect(settings_for(1, qdrant_api_key=secret))

    if key and key.strip():
        assert key not in "".join(traceback.format_exception(caught.value))


def test_connecting_sends_nothing() -> None:
    # The check of the client library would start a request in the background.
    with fake_qdrant(answer("200 OK", server_info("1.20.4"))) as server:
        client = connect(settings_for(server.port))
        time.sleep(0.3)
        assert server.requests == []

        check_server(client)
        assert len(server.requests) == 1
        client.close()


@pytest.mark.parametrize("version", ["1.18.0", "1.22.0", "2.20.4", "unknown"])
def test_server_version_that_does_not_fit(version: str) -> None:
    with fake_qdrant(answer("200 OK", server_info(version))) as server:
        assert "does not fit the client" in request_fails(server, VectorStoreError)


@pytest.mark.parametrize(
    "behave",
    [
        pytest.param(wait_for_client, id="no answer"),
        pytest.param(drip(b"HTTP/1.1 200 OK\r\nX-Slow: ", b"x" * 50), id="slow headers"),
        pytest.param(drip(HEAD + b"\r\n", b" " * 50), id="slow body"),
    ],
)
def test_slow_answer_stops_after_the_limit(behave: Behavior) -> None:
    with fake_qdrant(behave) as server:
        start = time.monotonic()
        request_fails(server, VectorStoreTimeoutError)

        assert 0.9 < time.monotonic() - start < 3
        assert len(server.requests) == 1


def test_many_requests_at_once_have_the_same_limit() -> None:
    """None of them may wait for a free connection first. Pools often have 10 connections."""
    count = 21
    start = threading.Barrier(count)

    def request(_: int) -> float:
        start.wait()
        begin = time.monotonic()
        with pytest.raises(VectorStoreTimeoutError):
            check_server(client)
        return time.monotonic() - begin

    with fake_qdrant(wait_for_client) as server, ThreadPoolExecutor(count) as threads:
        client = connect(settings_for(server.port))
        durations = list(threads.map(request, range(count)))
        client.close()

        assert min(durations) > 0.9
        assert max(durations) < 1.9
        assert len(server.requests) == count


def test_sending_stops_after_the_limit() -> None:
    def never_read(_: socket.socket) -> None:
        server.stopped.wait(10)

    points = [PointStruct(id=1, vector=[0.0], payload={"large": "x" * 20_000_000})]
    with fake_qdrant(never_read, read=False) as server:
        client = connect(settings_for(server.port))
        start = time.monotonic()
        with pytest.raises(VectorStoreTimeoutError), qdrant_errors():
            client.upsert("any", points)

        assert 0.9 < time.monotonic() - start < 3
        client.close()


def test_connecting_stops_after_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[float] = []

    def connection_without_answer(_: object, limit: float) -> socket.socket:
        limits.append(limit)
        raise TimeoutError

    monkeypatch.setattr(socket, "create_connection", connection_without_answer)
    client = connect(settings_for(1))
    with pytest.raises(VectorStoreTimeoutError):
        check_server(client)

    # A little time has passed since the request started.
    assert len(limits) == 1
    assert 0.9 < limits[0] <= 1
    client.close()


def test_server_that_is_not_running() -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    client = connect(settings_for(port, qdrant_timeout_seconds=5))

    with pytest.raises(VectorStoreUnavailableError, match="cannot be reached"):
        check_server(client)
    client.close()


@pytest.mark.parametrize(
    "behave",
    [
        pytest.param(answer("500 Internal Server Error"), id="error"),
        pytest.param(answer("503 Service Unavailable"), id="unavailable"),
        pytest.param(answer("429 Too Many Requests", headers="Retry-After: 1\r\n"), id="busy"),
        pytest.param(answer("429 Too Many Requests"), id="busy without a time"),
        pytest.param(answer("307 Redirect", headers="Location: /other\r\n"), id="redirect"),
        pytest.param(answer("200 OK", b"<html>"), id="not JSON"),
        pytest.param(answer("200 OK", b"[]"), id="other JSON"),
        pytest.param(lambda connection: connection.sendall(HEAD + b"\r\n{"), id="incomplete"),
        pytest.param(lambda connection: None, id="closed"),
    ],
)
def test_failed_request_is_not_repeated(behave: Behavior) -> None:
    with fake_qdrant(behave) as server:
        request_fails(server, VectorStoreError)

        assert len(server.requests) == 1


@pytest.mark.parametrize("status", ["401 Unauthorized", "403 Forbidden"])
def test_wrong_key(status: str) -> None:
    with fake_qdrant(answer(status, KEY.encode())) as server:
        assert "rejected the key" in request_fails(server, VectorStoreConfigurationError)


def test_real_server_rejects_another_key(qdrant_settings: Settings) -> None:
    client = connect(qdrant_settings.model_copy(update={"qdrant_api_key": SecretStr(KEY)}))

    with pytest.raises(VectorStoreConfigurationError, match="rejected the key"):
        prepare_collection(client, EmbeddingVersion("test-model", "1"), "coderag_test_any")
    client.close()


def test_real_server_sends_no_cors_headers(qdrant: QdrantClient, qdrant_settings: Settings) -> None:
    check_server(qdrant)
    with socket.create_connection(("127.0.0.1", qdrant_settings.qdrant_port), 5) as connection:
        connection.sendall(
            b"GET / HTTP/1.1\r\nHost: x\r\napi-key: test\r\nOrigin: https://other.example\r\n"
            b"Connection: close\r\n\r\n"
        )
        received = b"".join(iter(lambda: connection.recv(4096), b""))

    assert received.startswith(b"HTTP/1.1 200")
    assert b"access-control" not in received.lower()


@pytest.mark.parametrize(
    "behave",
    [answer("200 OK", server_info("1.20.4")), answer("500 Error"), answer("200 OK", b"<html>")],
)
def test_key_is_sent_but_never_shown(behave: Behavior, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    shown = ""
    with fake_qdrant(behave) as server:
        client = connect(settings_for(server.port))
        try:
            check_server(client)
        except VectorStoreError as error:
            shown = "".join(traceback.format_exception(error))
        shown += repr(client) + repr(settings_for(server.port))
        client.close()

        assert f"api-key: {KEY}".encode() in server.requests[0]
    assert caplog.records  # HTTPX logs its requests, so an empty log would prove nothing.
    assert KEY not in caplog.text + shown


@pytest.mark.parametrize(
    "behave",
    [
        pytest.param(answer("200 OK", server_info(KEY)), id="version"),
        pytest.param(answer("200 OK", server_info(f"1.20.{KEY}")), id="part of the version"),
        pytest.param(answer("200 OK", server_info(f"9.{KEY}.0")), id="other part of the version"),
        pytest.param(answer("200 OK", json.dumps({"version": {KEY: KEY}}).encode()), id="type"),
        pytest.param(answer("200 OK", KEY.encode()), id="not JSON"),
        pytest.param(answer("500 Error", KEY.encode()), id="body of an error"),
        pytest.param(answer(f"500 {KEY}"), id="reason"),
        pytest.param(answer("500 Error", headers=f"X-Other: {KEY}\r\n"), id="header"),
        pytest.param(answer("429 Busy", headers=f"Retry-After: {KEY}\r\n"), id="waiting time"),
        pytest.param(
            lambda connection: connection.sendall(f"{KEY}\r\n\r\n".encode()), id="no HTTP"
        ),
    ],
)
def test_server_cannot_make_the_application_show_the_key(
    behave: Behavior, caplog: pytest.LogCaptureFixture
) -> None:
    """A server gets the key with every request, so it can send it back in any part of an answer."""
    caplog.set_level(logging.DEBUG)
    shown = ""
    with fake_qdrant(behave) as server:
        client = connect(settings_for(server.port))
        try:
            check_server(client)
        except VectorStoreError as error:
            shown = f"{error} {error!r} {''.join(traceback.format_exception(error))}"
            logging.getLogger("application").exception("Failed")
        client.close()

        assert f"api-key: {KEY}".encode() in server.requests[0]
    assert KEY not in shown
    assert KEY not in caplog.text


@pytest.mark.parametrize("name", ["HTTP_PROXY", "http_proxy", "ALL_PROXY"])
def test_proxy_never_gets_the_key(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    good = answer("200 OK", server_info("1.20.4"))
    with fake_qdrant(good) as server, fake_qdrant(good) as proxy:
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        client = connect(settings_for(server.port))
        check_server(client)
        client.close()

        assert (len(server.requests), len(proxy.requests)) == (1, 0)


def test_methods_that_repeat_requests_are_not_used() -> None:
    sources = [path.read_text("utf-8") for path in (BACKEND / "app").rglob("*.py")]

    def used(method: str) -> bool:
        return any(f".{method}(" in text for text in sources)

    assert used("upsert")
    assert not used("upload_points")
    assert not used("upload_collection")
