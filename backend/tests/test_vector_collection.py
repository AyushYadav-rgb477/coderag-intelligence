"""Tests for creating and checking the collection, on a real Qdrant server."""

import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from httpx import Headers
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    CollectionClusterInfo,
    Datatype,
    Distance,
    KeywordIndexParams,
    KeywordIndexType,
    PointStruct,
    ReplicaState,
    ScalarQuantization,
    ScalarQuantizationConfig,
    ScalarType,
    SparseVectorParams,
    VectorParams,
)

from app.config import Settings
from app.embeddings.model import EmbeddingVersion
from app.indexing.collection import (
    INDEXES,
    VECTORS,
    IncompatibleCollectionError,
    prepare_collection,
)
from app.indexing.qdrant import VectorStoreError, connect

VERSION = EmbeddingVersion("test-model", "1" * 40)
METADATA = {
    "application": "coderag-intelligence",
    "schema_version": 1,
    "embedding_model": VERSION.model,
    "embedding_revision": VERSION.revision,
    "state": "ready",
}
KEYWORD = KeywordIndexParams(type=KeywordIndexType.KEYWORD)
POINT = PointStruct(id=1, vector=[1.0] + [0.0] * 383, payload={"repository": "a", "build": "b"})

# What is wrong with a collection, and what the error must mention.
WRONG: list[tuple[dict[str, Any], str]] = [
    ({"vectors_config": VectorParams(size=383, distance=Distance.COSINE)}, "vectors"),
    ({"vectors_config": VectorParams(size=384, distance=Distance.DOT)}, "vectors"),
    ({"vectors_config": {"other": VECTORS}}, "vectors"),
    (
        {"vectors_config": VECTORS.model_copy(update={"datatype": Datatype.FLOAT16})},
        "vectors",
    ),
    ({"sparse_vectors_config": {"words": SparseVectorParams()}}, "sparse_vectors"),
    (
        {
            "quantization_config": ScalarQuantization(
                scalar=ScalarQuantizationConfig(type=ScalarType.INT8)
            )
        },
        "quantization",
    ),
    ({"metadata": {**METADATA, "application": "other"}}, "application"),
    ({"metadata": {**METADATA, "schema_version": 2}}, "schema_version"),
    # Python calls the first two equal to 1.
    ({"metadata": {**METADATA, "schema_version": True}}, "schema_version"),
    ({"metadata": {**METADATA, "schema_version": 1.0}}, "schema_version"),
    ({"metadata": {**METADATA, "schema_version": "1"}}, "schema_version"),
    ({"metadata": {**METADATA, "schema_version": [1]}}, "schema_version"),
    ({"metadata": {**METADATA, "embedding_model": "other"}}, "embedding_model"),
    ({"metadata": {**METADATA, "embedding_revision": "2"}}, "embedding_revision"),
    ({"indexes": {**INDEXES, "repository": KEYWORD}}, "index of repository"),
    ({"indexes": {**INDEXES, "build": "uuid"}}, "index of build"),
]
# These cannot be combined with the state "incomplete", or are normal then.
WRONG_IF_READY: list[tuple[dict[str, Any], str]] = [
    ({"indexes": {}}, "index of repository, index of build"),
    ({"indexes": {"repository": INDEXES["repository"]}}, "index of build"),
    ({"metadata": {**METADATA, "state": "other"}}, "state"),
    ({"metadata": None}, "application, .*state"),
]


def create(client: QdrantClient, name: str, indexes: Any = None, **changes: Any) -> None:
    """Create a collection that is complete and compatible, except for the changes."""
    client.create_collection(name, **{"vectors_config": VECTORS, "metadata": METADATA, **changes})
    for field, index in (INDEXES if indexes is None else indexes).items():
        client.create_payload_index(name, field, field_schema=index)


def snapshot(client: QdrantClient, name: str) -> tuple[object, ...]:
    """Everything that must not change when a collection is rejected."""
    info = client.get_collection(name)
    # As JSON, because Python calls 1, 1.0 and True equal.
    return (
        info.config.model_dump_json(),
        info.payload_schema,
        info.created_at,
        client.scroll(name, with_vectors=True),
    )


def assert_ready(client: QdrantClient, name: str) -> None:
    info = client.get_collection(name)
    assert info.config.metadata == METADATA
    assert info.config.params.vectors == VectorParams(size=384, distance=Distance.COSINE)
    assert {field: index.params for field, index in info.payload_schema.items()} == {
        "repository": KeywordIndexParams(type=KeywordIndexType.KEYWORD, is_tenant=True),
        "build": KEYWORD,
    }


def test_collection_is_created(qdrant: QdrantClient, collection: str) -> None:
    prepare_collection(qdrant, VERSION, collection)

    assert_ready(qdrant, collection)


def test_second_call_changes_nothing(qdrant: QdrantClient, collection: str) -> None:
    prepare_collection(qdrant, VERSION, collection)
    qdrant.upsert(collection, [POINT])
    before = snapshot(qdrant, collection)

    prepare_collection(qdrant, VERSION, collection)

    assert snapshot(qdrant, collection) == before


@pytest.mark.parametrize(
    ("state", "changes", "message"),
    [
        *[("ready", *wrong) for wrong in WRONG + WRONG_IF_READY],
        *[("incomplete", *wrong) for wrong in WRONG],
    ],
)
def test_other_collection_is_rejected_and_kept(
    qdrant: QdrantClient, collection: str, state: str, changes: dict[str, Any], message: str
) -> None:
    if state == "incomplete":
        metadata = {**changes.get("metadata", METADATA), "state": state}
        changes = {**changes, "metadata": metadata}
    create(qdrant, collection, **changes)
    before = snapshot(qdrant, collection)

    with pytest.raises(IncompatibleCollectionError, match=message):
        prepare_collection(qdrant, VERSION, collection)

    assert snapshot(qdrant, collection) == before


@pytest.mark.parametrize("requests", range(4))
def test_interrupted_creation_is_continued(
    qdrant: QdrantClient, collection: str, monkeypatch: pytest.MonkeyPatch, requests: int
) -> None:
    """Stop after each of the requests that change something: one collection, two indexes, state."""
    done = 0

    def stop_after_some(method: Any) -> Any:
        def call(*arguments: Any, **options: Any) -> Any:
            nonlocal done
            if done == requests:
                raise KeyboardInterrupt
            done += 1
            return method(*arguments, **options)

        return call

    with monkeypatch.context() as patch:
        for name in ("create_collection", "create_payload_index", "update_collection"):
            patch.setattr(qdrant, name, stop_after_some(getattr(qdrant, name)))
        with pytest.raises(KeyboardInterrupt):
            prepare_collection(qdrant, VERSION, collection)
    if requests:
        metadata = qdrant.get_collection(collection).config.metadata
        assert metadata == {**METADATA, "state": "incomplete"}

    prepare_collection(qdrant, VERSION, collection)

    assert_ready(qdrant, collection)


def activate_later(client: QdrantClient, patch: pytest.MonkeyPatch, polls: int) -> list[str]:
    """Let a real collection behave as if Qdrant had listed it, but not activated it yet.

    Qdrant 1.20.4 then answers with "Initializing" when it is asked for the state of the shards,
    and with the error 500 to requests that read the collection. The returned list gets the names
    of all methods that are called.
    """
    calls: list[str] = []
    left = polls

    def cluster_info(name: str) -> CollectionClusterInfo:
        nonlocal left
        calls.append("collection_cluster_info")
        info = real_cluster_info(name)
        if left:
            left -= 1
            info.local_shards[0].state = ReplicaState.INITIALIZING
        return info

    def needs_active(name: str, method: Any) -> Any:
        def call(*arguments: Any, **options: Any) -> Any:
            calls.append(name)
            if left:
                raise UnexpectedResponse(500, "Internal Server Error", b"", Headers())
            return method(*arguments, **options)

        return call

    real_cluster_info = client.collection_cluster_info
    patch.setattr(client, "collection_cluster_info", cluster_info)
    for name in ("get_collection", "count", "create_payload_index", "update_collection"):
        patch.setattr(client, name, needs_active(name, getattr(client, name)))
    return calls


def test_existing_collection_that_is_not_active_yet(
    qdrant: QdrantClient, collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_collection(qdrant, VERSION, collection)
    with monkeypatch.context() as patch:
        calls = activate_later(qdrant, patch, polls=3)
        prepare_collection(qdrant, VERSION, collection)

    assert calls == ["collection_cluster_info"] * 4 + ["count", "get_collection"]
    assert_ready(qdrant, collection)


def test_collection_of_another_process_that_is_not_active_yet(
    qdrant: QdrantClient, collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other process creates it after the first look, so creating it again is a conflict."""
    create_collection = qdrant.create_collection
    calls: list[str] = []
    with monkeypatch.context() as patch:

        def create_second(*arguments: Any, **options: Any) -> bool:
            nonlocal calls
            create_collection(*arguments, **options)
            calls = activate_later(qdrant, patch, polls=3)
            return create_collection(*arguments, **options)

        patch.setattr(qdrant, "create_collection", create_second)
        prepare_collection(qdrant, VERSION, collection)

    assert calls[:6] == ["collection_cluster_info"] * 4 + ["count", "get_collection"]
    assert_ready(qdrant, collection)


def test_other_collection_is_rejected_after_it_became_active(
    qdrant: QdrantClient, collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    create(qdrant, collection, metadata={**METADATA, "schema_version": 2})
    before = snapshot(qdrant, collection)
    with monkeypatch.context() as patch:
        calls = activate_later(qdrant, patch, polls=3)
        with pytest.raises(IncompatibleCollectionError, match="schema_version"):
            prepare_collection(qdrant, VERSION, collection)

    assert calls == ["collection_cluster_info"] * 4 + ["count", "get_collection"]
    assert snapshot(qdrant, collection) == before


def test_incomplete_collection_with_points_is_kept(qdrant: QdrantClient, collection: str) -> None:
    create(qdrant, collection, indexes={}, metadata={**METADATA, "state": "incomplete"})
    qdrant.upsert(collection, [POINT])
    before = snapshot(qdrant, collection)

    with pytest.raises(IncompatibleCollectionError, match="contains points"):
        prepare_collection(qdrant, VERSION, collection)

    assert snapshot(qdrant, collection) == before


def test_collection_that_is_finished_and_used_by_another_process(
    qdrant: QdrantClient, collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other process finishes and stores a point just before the points are counted."""
    create(qdrant, collection, indexes={}, metadata={**METADATA, "state": "incomplete"})
    count = qdrant.count

    def finish_then_count(*arguments: Any, **options: Any) -> Any:
        monkeypatch.undo()
        prepare_collection(qdrant, VERSION, collection)
        qdrant.upsert(collection, [POINT])
        return count(*arguments, **options)

    monkeypatch.setattr(qdrant, "count", finish_then_count)
    prepare_collection(qdrant, VERSION, collection)

    assert_ready(qdrant, collection)
    assert qdrant.count(collection).count == 1


def test_collection_that_disappears(
    qdrant: QdrantClient, collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    create(qdrant, collection)
    count = qdrant.count

    def count_then_delete(*arguments: Any, **options: Any) -> Any:
        result = count(*arguments, **options)
        qdrant.delete_collection(collection)
        return result

    monkeypatch.setattr(qdrant, "count", count_then_delete)
    with pytest.raises(VectorStoreError, match="was deleted by something else"):
        prepare_collection(qdrant, VERSION, collection)

    assert not qdrant.collection_exists(collection)


def test_many_threads_create_the_same_collection(
    qdrant: QdrantClient, qdrant_settings: Settings, collection: str
) -> None:
    start = threading.Barrier(8)

    def prepare(_: int) -> None:
        client = connect(qdrant_settings)
        start.wait()
        prepare_collection(client, VERSION, collection)
        client.close()

    with ThreadPoolExecutor(8) as threads:
        list(threads.map(prepare, range(8)))

    assert_ready(qdrant, collection)


def test_processes_create_the_same_collection(
    qdrant: QdrantClient, qdrant_settings: Settings, collection: str
) -> None:
    program = f"""
import sys
from app.config import Settings
from app.embeddings.model import EmbeddingVersion
from app.indexing.collection import prepare_collection
from app.indexing.qdrant import connect
client = connect(Settings(qdrant_port={qdrant_settings.qdrant_port}, qdrant_api_key="test"))
print("ready", flush=True)
sys.stdin.readline()
version = EmbeddingVersion({VERSION.model!r}, {VERSION.revision!r})
prepare_collection(client, version, {collection!r})
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", program],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    try:
        for process in processes:
            assert process.stdout
            assert process.stdout.readline() == "ready\n"
        for process in processes:
            assert process.stdin
            process.stdin.write("\n")
            process.stdin.flush()
        results = [process.communicate(timeout=60) for process in processes]
    finally:
        for process in processes:
            process.kill()
            process.wait()

    assert [process.returncode for process in processes] == [0, 0, 0], results
    assert_ready(qdrant, collection)
