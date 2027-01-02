"""The collection that holds the vectors of all repositories. ADR 0022 explains its settings."""

from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    CollectionInfo,
    Distance,
    KeywordIndexParams,
    KeywordIndexType,
    VectorParams,
)

from app.embeddings.model import DIMENSIONS, EmbeddingVersion
from app.indexing.qdrant import VectorStoreError, check_server, qdrant_errors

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

    Raises:
        IncompatibleCollectionError: The collection exists with other settings.
        VectorStoreError: Qdrant failed.
    """
    check_server(client)
    if _read(client, name) is None:
        _create(client, version, name)

    # Count first. Points are written only to a ready collection, so if another process finishes
    # and uses it in between, the state that is read afterwards is "ready".
    with qdrant_errors():
        points = client.count(name, exact=True).count
    info = _read_existing(client, name)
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
    _check_indexes(_read_existing(client, name), name)
    with qdrant_errors():
        client.update_collection(name, metadata={_STATE: _READY})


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


def _read(client: QdrantClient, name: str) -> CollectionInfo | None:
    with qdrant_errors():
        try:
            return client.get_collection(name)
        except UnexpectedResponse as error:
            if error.status_code == 404:
                return None
            raise


def _read_existing(client: QdrantClient, name: str) -> CollectionInfo:
    info = _read(client, name)
    if info is None:
        raise VectorStoreError(f"The Qdrant collection {name!r} was deleted by something else.")
    return info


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
