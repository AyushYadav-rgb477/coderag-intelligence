"""Tests for waiting until Qdrant has activated a new collection, with a server that misbehaves."""

import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fake_qdrant import Behavior, FakeQdrant, answer, fake_qdrant, one_after_another
from pydantic import SecretStr
from qdrant_client import QdrantClient

from app.config import Settings
from app.embeddings.model import EmbeddingVersion
from app.indexing import collection
from app.indexing.collection import prepare_collection
from app.indexing.qdrant import (
    VectorStoreConfigurationError,
    VectorStoreError,
    VectorStoreTimeoutError,
    check_server,
    connect,
)
from app.indexing.timed_transport import one_time_limit


def shards(*states: str) -> Behavior:
    """The answer of Qdrant 1.20.4 to ``GET /collections/{name}/cluster``."""
    local = [{"shard_id": i, "points_count": 0, "state": s} for i, s in enumerate(states)]
    result = {
        "peer_id": 1,
        "shard_count": len(states),
        "local_shards": local,
        "remote_shards": [],
        "shard_transfers": [],
    }
    return answer("200 OK", json.dumps({"result": result, "status": "ok", "time": 0}).encode())


def slow(behave: Behavior, seconds: float) -> Behavior:
    def wait(connection: socket.socket) -> None:
        time.sleep(seconds)
        behave(connection)

    return wait


def hang_up(connection: socket.socket) -> None:
    """Close the connection without an answer."""


def never_answer(connection: socket.socket) -> None:
    while connection.recv(65536):
        pass


VERSION_ANSWER = answer("200 OK", b'{"title": "qdrant", "version": "1.20.4"}')
INITIALIZING = shards("Initializing")
MISSING = answer("404 Not Found")
CONFLICT = answer("409 Conflict")
ERROR = answer("500 Internal Server Error")

STATE = "GET /collections/new/cluster"
CREATE = "PUT /collections/new"
COUNT = "POST /collections/new/points/count"

# How the collection is found before anything else happens: at the first look, or after a conflict.
PATHS = pytest.mark.parametrize(
    ("before", "sent"),
    [
        pytest.param([VERSION_ANSWER], ["GET /"], id="exists"),
        pytest.param(
            [VERSION_ANSWER, MISSING, CONFLICT], ["GET /", STATE, CREATE], id="created by another"
        ),
    ],
)


def client_for(server: FakeQdrant) -> QdrantClient:
    return connect(
        Settings(qdrant_port=server.port, qdrant_api_key=SecretStr("key"), qdrant_timeout_seconds=1)
    )


def sent_to(server: FakeQdrant) -> list[str]:
    """The method and path of every request, without the options after the path."""
    # If the time ends right after connecting, nothing is sent.
    lines = [request.split(b"\r\n")[0].decode() for request in server.requests if request]
    return [line.rsplit(" ", 1)[0].split("?")[0] for line in lines]


def prepare_fails(server: FakeQdrant, error: type[VectorStoreError]) -> float:
    """Return how many seconds it took to fail."""
    client = client_for(server)
    start = time.monotonic()
    with pytest.raises(VectorStoreError) as caught:
        prepare_collection(client, EmbeddingVersion("model", "1"), "new")
    seconds = time.monotonic() - start
    assert type(caught.value) is error
    client.close()
    return seconds


@PATHS
def test_collection_that_never_becomes_active(before: list[Behavior], sent: list[str]) -> None:
    with fake_qdrant(one_after_another(*before, INITIALIZING)) as server:
        seconds = prepare_fails(server, VectorStoreTimeoutError)

    requests = sent_to(server)
    assert requests[: len(sent)] == sent
    # Nothing but the state is asked for again, at most every 0.05 seconds.
    polls = requests[len(sent) :]
    assert set(polls) == {STATE}
    assert 2 <= len(polls) <= 21
    assert 0.9 < seconds < 1.9


def test_slow_answers_do_not_start_the_limit_again() -> None:
    """Each answer is fast enough on its own, but not all of them together."""
    with fake_qdrant(one_after_another(VERSION_ANSWER, slow(INITIALIZING, 0.4))) as server:
        seconds = prepare_fails(server, VectorStoreTimeoutError)

    assert len(server.requests) <= 4
    assert 0.9 < seconds < 1.9


def test_earlier_requests_count_towards_the_limit() -> None:
    behave = one_after_another(slow(VERSION_ANSWER, 0.7), slow(shards("Active"), 0.7))
    with fake_qdrant(behave) as server:
        seconds = prepare_fails(server, VectorStoreTimeoutError)

    assert sent_to(server) == ["GET /", STATE]
    assert 0.9 < seconds < 1.4


def test_last_request_has_only_the_rest_of_the_time() -> None:
    behave = one_after_another(VERSION_ANSWER, slow(INITIALIZING, 0.5), never_answer)
    with fake_qdrant(behave) as server:
        seconds = prepare_fails(server, VectorStoreTimeoutError)

    assert sent_to(server) == ["GET /", STATE, STATE]
    assert 0.9 < seconds < 1.4


def test_waiting_is_limited_by_the_rest_of_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collection, "POLL_SECONDS", 5)
    with fake_qdrant(one_after_another(VERSION_ANSWER, INITIALIZING)) as server:
        seconds = prepare_fails(server, VectorStoreTimeoutError)

    assert sent_to(server) == ["GET /", STATE]
    assert 0.9 < seconds < 1.9


@PATHS
@pytest.mark.parametrize("polls", [0, 2])
@pytest.mark.parametrize(
    ("behave", "error"),
    [
        pytest.param(ERROR, VectorStoreError, id="500"),
        pytest.param(answer("503 Service Unavailable"), VectorStoreError, id="503"),
        pytest.param(
            answer("429 Too Many Requests", headers="Retry-After: 0\r\n"),
            VectorStoreError,
            id="429",
        ),
        pytest.param(answer("401 Unauthorized"), VectorStoreConfigurationError, id="401"),
        pytest.param(answer("403 Forbidden"), VectorStoreConfigurationError, id="403"),
        pytest.param(hang_up, VectorStoreError, id="connection closed"),
        pytest.param(answer("200 OK", b"no JSON"), VectorStoreError, id="no JSON"),
        pytest.param(shards(), VectorStoreError, id="no shard"),
        pytest.param(shards("Dead"), VectorStoreError, id="dead"),
        pytest.param(shards("Initializing", "Dead"), VectorStoreError, id="one dead"),
        pytest.param(shards("Partial"), VectorStoreError, id="partial"),
        pytest.param(shards("Unknown"), VectorStoreError, id="unknown state"),
    ],
)
def test_other_problems_end_the_waiting_at_once(
    before: list[Behavior],
    sent: list[str],
    polls: int,
    behave: Behavior,
    error: type[VectorStoreError],
) -> None:
    # If it asked again, the collection would be active.
    behaviors = [*before, *[INITIALIZING] * polls, behave, shards("Active")]
    with fake_qdrant(one_after_another(*behaviors)) as server:
        prepare_fails(server, error)

    assert sent_to(server) == [*sent, *[STATE] * (polls + 1)]


@PATHS
def test_error_of_an_active_collection_is_not_repeated(
    before: list[Behavior], sent: list[str]
) -> None:
    """The same error 500 that an inactive collection gives has another cause here."""
    behaviors = [*before, INITIALIZING, shards("Active"), ERROR]
    with fake_qdrant(one_after_another(*behaviors)) as server:
        prepare_fails(server, VectorStoreError)

    assert sent_to(server) == [*sent, STATE, STATE, COUNT]


def test_failed_creation_is_not_repeated() -> None:
    with fake_qdrant(one_after_another(VERSION_ANSWER, MISSING, ERROR)) as server:
        prepare_fails(server, VectorStoreError)

    assert sent_to(server) == ["GET /", STATE, CREATE]


def test_collection_that_is_deleted_after_a_conflict() -> None:
    with fake_qdrant(one_after_another(VERSION_ANSWER, MISSING, CONFLICT, MISSING)) as server:
        prepare_fails(server, VectorStoreError)

    assert sent_to(server) == ["GET /", STATE, CREATE, STATE]


def test_shared_limit_does_not_affect_other_requests() -> None:
    with fake_qdrant(VERSION_ANSWER) as server, ThreadPoolExecutor(1) as other_thread:
        client = client_for(server)
        with one_time_limit():
            check_server(client)
            time.sleep(1.1)
            with pytest.raises(VectorStoreTimeoutError):
                check_server(client)
            other_thread.submit(check_server, client).result()
        check_server(client)
        client.close()
    assert len(server.requests) == 3
