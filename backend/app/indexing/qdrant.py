"""The connection to Qdrant. ADR 0022 explains its limits."""

import importlib.metadata
from collections.abc import Iterator
from contextlib import contextmanager

from qdrant_client import QdrantClient
from qdrant_client.common.client_exceptions import QdrantException
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.config import Settings
from app.indexing.timed_transport import TimedTransport

# Not "localhost", which can have two addresses.
HOST = "127.0.0.1"


class VectorStoreError(Exception):
    """Qdrant did not do what was requested. The message can be shown to users.

    It never contains the API key, and no text from the server, which could send the key back.
    Errors of the client are not shown with it, because they refer to the request with its headers.
    """


class VectorStoreConfigurationError(VectorStoreError):
    """The settings for Qdrant are missing or wrong."""


class VectorStoreUnavailableError(VectorStoreError):
    """Qdrant cannot be reached."""


class VectorStoreTimeoutError(VectorStoreUnavailableError):
    """Qdrant did not answer in time. A change may still have been made, or may follow."""


def connect(settings: Settings) -> QdrantClient:
    """Create a client from the settings. It connects when it is first used.

    Every request stops after ``qdrant_timeout_seconds`` and is sent only once. Do not use
    ``upload_points`` or ``upload_collection`` of the client, which repeat failed requests.

    Raises:
        VectorStoreConfigurationError: The API key is missing or cannot be sent.
    """
    key = settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else ""
    if not key:
        raise VectorStoreConfigurationError(
            "Set CODERAG_QDRANT_API_KEY in the .env file or the environment."
        )
    # Check this here, because the HTTP library repeats the key in its error.
    if any(not "!" <= character <= "~" for character in key):
        raise VectorStoreConfigurationError(
            "CODERAG_QDRANT_API_KEY contains spaces, control characters or non-ASCII characters."
        )
    return QdrantClient(
        url=f"http://{HOST}:{settings.qdrant_port}",
        # The parameter "api_key" warns about HTTP, which is fine on this computer.
        headers={"api-key": key},
        transport=TimedTransport(settings.qdrant_timeout_seconds),
        # Proxies from the environment would receive the key.
        trust_env=False,
        # It runs in a thread, ignores the transport and only warns. See check_server.
        check_compatibility=False,
    )


def check_server(client: QdrantClient) -> None:
    """Check that the server answers and fits the version of the client.

    Qdrant tells its version to everyone, so this does not check the API key.

    Raises:
        VectorStoreError: It does not. The subclasses tell why.
    """
    with qdrant_errors():
        server = client.info().version
    version = importlib.metadata.version("qdrant-client")
    major, minor = (int(part) for part in version.split(".")[:2])
    # The rule of the client. Its own function writes the text from the server to the log.
    fitting = {f"{major}.{number}" for number in (minor - 1, minor, minor + 1)}
    if ".".join(server.split(".")[:2]) not in fitting:
        # Never repeat the version of the server, which could be any text, even the API key.
        raise VectorStoreError(
            f"The version of the Qdrant server does not fit the client {version}. Use the version "
            "in compose.yaml."
        )


@contextmanager
def qdrant_errors() -> Iterator[None]:
    """Translate the errors of the client."""
    try:
        yield
    except ResponseHandlingException as error:
        raise _connection_error(error.source) from None
    except UnexpectedResponse as error:
        if error.status_code in (401, 403):
            raise VectorStoreConfigurationError(
                "Qdrant rejected the key in CODERAG_QDRANT_API_KEY."
            ) from None
        raise VectorStoreError(f"Qdrant answered with the error {error.status_code}.") from None
    except ValueError:  # The answer is not JSON.
        raise _connection_error(ValueError()) from None
    except QdrantException:
        raise VectorStoreError("Qdrant has too many requests. Try again later.") from None


def _connection_error(source: Exception) -> VectorStoreError:
    if isinstance(source, TimeoutError):
        return VectorStoreTimeoutError(
            "Qdrant did not answer within CODERAG_QDRANT_TIMEOUT_SECONDS."
        )
    if isinstance(source, OSError):
        return VectorStoreUnavailableError(
            "Qdrant cannot be reached. Check that it runs and that CODERAG_QDRANT_PORT is right."
        )
    return VectorStoreError("Qdrant closed the connection early or gave an answer that is invalid.")
