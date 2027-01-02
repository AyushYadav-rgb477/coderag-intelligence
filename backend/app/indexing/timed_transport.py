"""HTTP requests with one time limit for the whole request.

The usual timeout of HTTPX starts again with every piece of data. A server that sends one byte every
few seconds would never reach it. Here, connecting, sending and receiving share one limit.
"""

import socket
import time
from collections.abc import Iterable, Iterator
from typing import Any

import httpcore
import httpx


class _TimedConnection(httpcore.NetworkStream):
    """A connection for one request. It ignores the time limits of the caller and has its own."""

    def __init__(self, connection: socket.socket, end: float) -> None:
        self._socket = connection
        self._end = end

    def _limit_next_step(self) -> None:
        remaining = self._end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self._socket.settimeout(remaining)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self._limit_next_step()
        return self._socket.recv(max_bytes)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        data = memoryview(buffer)
        while data:
            self._limit_next_step()
            try:
                sent = self._socket.send(data)
            except ConnectionError as error:
                # The server may have rejected the request early. HTTPCore then reads its answer.
                raise httpcore.WriteError from error
            data = data[sent:]

    def close(self) -> None:
        self._socket.close()


class _TimedBackend(httpcore.NetworkBackend):
    def __init__(self, seconds: float) -> None:
        self._seconds = seconds

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        # The time starts here, because every request opens its own connection.
        end = time.monotonic() + self._seconds
        connection = socket.create_connection((host, port), self._seconds)
        # Without this, small requests can wait for the confirmation of an earlier packet.
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return _TimedConnection(connection, end)


class _Body(httpx.SyncByteStream):
    def __init__(self, response: httpcore.Response) -> None:
        self._response = response

    def __iter__(self) -> Iterator[bytes]:
        return self._response.iter_stream()

    def close(self) -> None:
        self._response.close()


class TimedTransport(httpx.BaseTransport):
    """Sends each request once, on a connection of its own, and never through a proxy.

    Use it with IP addresses. Looking up a name is not covered by the limit, and a name can have
    several addresses that are tried one after the other.
    """

    def __init__(self, seconds: float) -> None:
        self._pool = httpcore.ConnectionPool(
            max_keepalive_connections=0, retries=0, network_backend=_TimedBackend(seconds)
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._pool.handle_request(
            httpcore.Request(
                method=request.method,
                url=str(request.url),
                headers=request.headers.raw,
                content=request.stream,
            )
        )
        return httpx.Response(response.status, headers=response.headers, stream=_Body(response))

    def close(self) -> None:
        self._pool.close()
