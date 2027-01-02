"""HTTP requests with one time limit for the whole request.

The usual timeout of HTTPX starts again with every piece of data. A server that sends one byte every
few seconds would never reach it. Here, connecting, sending and receiving share one limit.
"""

import logging
import socket
import time
from collections.abc import Iterable, Iterator
from typing import Any

import httpcore
import httpx

# At the level DEBUG, these write the headers of answers and invalid answers to the log. A server
# knows the API key from the request and could send it back.
for _name in ("httpcore.connection", "httpcore.http11"):
    logging.getLogger(_name).setLevel(logging.INFO)


def _remaining(end: float) -> float:
    seconds = end - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


class _TimedConnection(httpcore.NetworkStream):
    """A connection for one request. It ignores the time limits of the caller and has its own."""

    def __init__(self, connection: socket.socket, end: float) -> None:
        self._socket = connection
        self._end = end

    def _limit_next_step(self) -> None:
        self._socket.settimeout(_remaining(self._end))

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
    def __init__(self, end: float) -> None:
        self._end = end

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        connection = socket.create_connection((host, port), _remaining(self._end))
        # Without this, small requests can wait for the confirmation of an earlier packet.
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return _TimedConnection(connection, self._end)


class _Body(httpx.SyncByteStream):
    def __init__(self, response: httpcore.Response, connection: httpcore.HTTPConnection) -> None:
        self._response = response
        self._connection = connection

    def __iter__(self) -> Iterator[bytes]:
        return self._response.iter_stream()

    def close(self) -> None:
        self._response.close()
        self._connection.close()


class TimedTransport(httpx.BaseTransport):
    """Sends each request once, on a connection of its own, and never through a proxy.

    There is no pool of connections. A request would wait there for a free one, and the number of
    connections would be a limit of its own.

    Use it with IP addresses. Looking up a name is not covered by the limit, and a name can have
    several addresses that are tried one after the other.
    """

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        backend = _TimedBackend(time.monotonic() + self._seconds)
        url = httpcore.URL(str(request.url))
        connection = httpcore.HTTPConnection(url.origin, retries=0, network_backend=backend)
        try:
            response = connection.handle_request(
                httpcore.Request(
                    method=request.method,
                    url=url,
                    headers=request.headers.raw,
                    content=request.stream,
                )
            )
        except BaseException:
            connection.close()
            raise
        return httpx.Response(
            response.status, headers=response.headers, stream=_Body(response, connection)
        )
