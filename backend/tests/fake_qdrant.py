"""A server that misbehaves in a chosen way, and counts the requests it gets."""

import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

Behavior = Callable[[socket.socket], None]


@dataclass
class FakeQdrant:
    port: int
    requests: list[bytes] = field(default_factory=list)
    stopped: threading.Event = field(default_factory=threading.Event)


def answer(status: str, body: bytes = b"{}", headers: str = "") -> Behavior:
    """Give a complete answer."""
    head = f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{headers}\r\n"
    return lambda connection: connection.sendall(head.encode() + body)


def drip(complete: bytes, slow: bytes) -> Behavior:
    """Send the first part at once, and then one byte every 0.2 seconds."""

    def behave(connection: socket.socket) -> None:
        connection.sendall(complete)
        for byte in slow:
            time.sleep(0.2)
            connection.sendall(bytes([byte]))

    return behave


@contextmanager
def fake_qdrant(behave: Behavior, *, read: bool = True) -> Iterator[FakeQdrant]:
    """Run the server. With ``read=False`` it accepts connections but never reads from them."""
    with socket.socket() as listener:
        if not read:
            # Keep the buffer small, or a large request would fit into it.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(0.1)
        server = FakeQdrant(listener.getsockname()[1])

        def serve(connection: socket.socket) -> None:
            with connection:
                connection.settimeout(10)
                try:
                    server.requests.append(connection.recv(65536) if read else b"")
                    behave(connection)
                except OSError:
                    pass  # The client gave up, which is what these tests want.

        def accept() -> None:
            while not server.stopped.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                threads.append(threading.Thread(target=serve, args=(connection,)))
                threads[-1].start()

        threads = [threading.Thread(target=accept)]
        threads[0].start()
        try:
            yield server
        finally:
            server.stopped.set()
            for thread in threads:
                thread.join()
