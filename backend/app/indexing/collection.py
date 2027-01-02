"""The collection that holds the vectors of all repositories. ADR 0022 explains its settings."""

import time

from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    CollectionInfo,
    Distance,
    KeywordIndexParams,
    KeywordIndexType,
    ReplicaState,
    VectorParams,
)

from app.embeddings.model import DIMENSIONS, EmbeddingVersion
from app.indexing.qdrant import (
    VectorStoreError,
    VectorStoreTimeoutError,
    check_server,
    qdrant_errors,
)
from app.indexing.timed_transport import SharedLimit, one_time_limit

COLLECTION = "code_chunks"

# Increase this when the payload, the point IDs or the indexes change.
SCHEMA_VERSION = 1

REPOSITORY_FIELD = "repository"
BUILD_FIELD = "build"

VECTORS = VectorParams(size=DIMENSIONS, distance=Distance.COSINE)
INDEXES = {
    # Qdrant stores the points of one tenant close together.
    REPOSITORY_FIELD: KeywordIndexParams(type=KeywordIndexType.KEYWORD, is_tenant=True),
    BUILD_FIELD: KeywordIndexParams(type=KeywordIndexType.KEYWORD),
}

# How long to wait before asking again whether a new collection is active.
POLL_SECONDS = 0.05

# The collection and its indexes need several requests, so it says itself whether all were made.
_STATE = "state"
_INCOMPLETE = "incomplete"
_READY = "ready"


class IncompatibleCollectionError(VectorStoreError):
    """The collection cannot be used. It was not changed."""


def prepare_collection(
    client: QdrantClient, version: EmbeddingVersion, name: str = COLLECTION
) -> None:
    """Create the collection if it does not exist, and check it otherwise.

    It is safe to call this again and from several processes at once. An interrupted creation is
    continued only if the collection is empty and was created by this application with the same
    settings. Nothing is ever deleted or created again.

    All requests and waits together take at most ``qdrant_timeout_seconds``.

    Raises:
        IncompatibleCollectionError: The collection exists with other settings.
        VectorStoreTimeoutError: The time was over, or the collection did not become active.
        VectorStoreError: Qdrant failed.
    """
    with one_time_limit() as limit:
        _prepare(client, version, name, limit)


def _prepare(
    client: QdrantClient, version: EmbeddingVersion, name: str, limit: SharedLimit
) -> None:
    check_server(client)
    if not _wait_until_active(client, name, limit):
        _create(client, version, name)
        # Another process may have created it, and Qdrant may not have activated it yet.
        if not _wait_until_active(client, name, limit):
            raise _deleted(name)

    # Count first. Points are written only to a ready collection, so if another process finishes
    # and uses it in between, the state that is read afterwards is "ready".
    with qdrant_errors():
        points = client.count(name, exact=True).count
    info = _read(client, name)
    _check_settings(info, version, name)
    if _state(info) == _READY:
        _check_indexes(info, name)
        return

    if points:
        raise IncompatibleCollectionError(
            f"The creation of the Qdrant collection {name!r} was not finished, but it contains "
            "points. It was not changed."
        )
    # Creating an index again with other settings would replace it.
    _check_indexes(info, name, complete=False)
    with qdrant_errors():
        for field, index in INDEXES.items():
            client.create_payload_index(name, field, field_schema=index, wait=True)
    _check_indexes(_read(client, name), name)
    with qdrant_errors():
        client.update_collection(name, metadata={_STATE: _READY})


def _wait_until_active(client: QdrantClient, name: str, limit: SharedLimit) -> bool:
    """Wait while Qdrant is creating the collection. Return whether the collection exists.

    Qdrant lists a new collection shortly before it activates its shards. Requests that read the
    collection fail in between with the error 500, which could also mean something else. The state
    of the shards is always available, so it is the only thing that is asked for repeatedly.
    """
    while True:
        with qdrant_errors():
            try:
                shards = client.collection_cluster_info(name).local_shards
            except UnexpectedResponse as error:
                if error.status_code == 404:
                    return False
                raise
        states = {shard.state for shard in shards}
        if states == {ReplicaState.ACTIVE}:
            return True
        if not states or states - {ReplicaState.ACTIVE, ReplicaState.INITIALIZING}:
            raise VectorStoreError(
                f"The Qdrant collection {name!r} is damaged or not available. It was not changed."
            )
        time.sleep(min(POLL_SECONDS, limit.remaining()))
        if not limit.remaining():
            raise VectorStoreTimeoutError(
                f"Qdrant did not finish creating the collection {name!r} within "
                "CODERAG_QDRANT_TIMEOUT_SECONDS."
            )


def _metadata(version: EmbeddingVersion) -> dict[str, str | int]:
    return {
        "application": "coderag-intelligence",
        "schema_version": SCHEMA_VERSION,
        "embedding_model": version.model,
        "embedding_revision": version.revision,
    }


def _create(client: QdrantClient, version: EmbeddingVersion, name: str) -> None:
    with qdrant_errors():
        try:
            client.create_collection(
                name,
                vectors_config=VECTORS,
                metadata={**_metadata(version), _STATE: _INCOMPLETE},
            )
        except UnexpectedResponse as error:
            if error.status_code != 409:  # Another process created it first.
                raise


def _read(client: QdrantClient, name: str) -> CollectionInfo:
    with qdrant_errors():
        try:
            return client.get_collection(name)
        except UnexpectedResponse as error:
            if error.status_code != 404:
                raise
    raise _deleted(name)


def _deleted(name: str) -> VectorStoreError:
    return VectorStoreError(f"The Qdrant collection {name!r} was deleted by something else.")


def _state(info: CollectionInfo) -> object:
    return (info.config.metadata or {}).get(_STATE)


def _check_settings(info: CollectionInfo, version: EmbeddingVersion, name: str) -> None:
    actual = info.config.metadata or {}
    wrong = [
        key
        for key, value in _metadata(version).items()
        # Compare the types too, because Python calls 1, 1.0 and True equal.
        if type(actual.get(key)) is not type(value) or actual[key] != value
    ]
    if _state(info) not in (_INCOMPLETE, _READY):
        wrong.append(_STATE)
    # This compares everything about the vectors, such as the dimensions, distance and number type.
    if info.config.params.vectors != VECTORS:
        wrong.append("vectors")
    if info.config.params.sparse_vectors:
        wrong.append("sparse_vectors")
    if info.config.quantization_config is not None:
        wrong.append("quantization")
    _reject(wrong, name)


def _check_indexes(info: CollectionInfo, name: str, *, complete: bool = True) -> None:
    """Check the indexes that exist, and with ``complete`` also that none is missing."""
    wrong = []
    for field, expected in INDEXES.items():
        actual = info.payload_schema.get(field)
        if complete if actual is None else actual.params != expected:
            wrong.append(f"index of {field}")
    _reject(wrong, name)


def _reject(wrong: list[str], name: str) -> None:
    if wrong:
        raise IncompatibleCollectionError(
            f"The Qdrant collection {name!r} does not fit this version of the application. "
            f"Different or missing: {', '.join(wrong)}. It was not changed."
        )
