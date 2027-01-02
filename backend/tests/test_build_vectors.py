"""Tests that the vectors of repositories and builds stay apart, on a real Qdrant server."""

import hashlib
import uuid

import pytest
from qdrant_client import QdrantClient

from app.embeddings.model import EmbeddingVersion, Vector
from app.indexing.build_vectors import BuildVectors, ChunkVector, point_id
from app.indexing.collection import prepare_collection
from app.indexing.qdrant import VectorStoreError
from app.ingestion.repository_url import RepositoryURL

REPOSITORY = RepositoryURL("owner", "first")
OTHER_REPOSITORY = RepositoryURL("owner", "second")
BUILD = uuid.UUID(int=1)
OTHER_BUILD = uuid.UUID(int=2)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def direction(*values: float) -> Vector:
    return (*values, *[0.0] * (384 - len(values)))


def chunk(name: str, vector: Vector, text: str = "text") -> ChunkVector:
    return ChunkVector(sha256(name), sha256(text), vector)


@pytest.fixture
def prepared(qdrant: QdrantClient, collection: str) -> str:
    prepare_collection(qdrant, EmbeddingVersion("test-model", "1"), collection)
    return collection


def test_points_lead_back_to_their_chunks(qdrant: QdrantClient, prepared: str) -> None:
    vectors = BuildVectors(qdrant, REPOSITORY, BUILD, prepared)
    near, far = chunk("near", direction(1.0, 0.1)), chunk("far", direction(0.1, 1.0))
    vectors.store([far, near])

    found = vectors.search(direction(1.0), 10)

    assert [result.identity for result in found] == [near.identity, far.identity]
    assert found[0].similarity == pytest.approx(0.995, abs=0.001)
    assert vectors.search(direction(1.0), 1) == found[:1]


def test_points_hold_only_hashes_and_ids(qdrant: QdrantClient, prepared: str) -> None:
    stored = chunk("one", direction(1.0))
    BuildVectors(qdrant, REPOSITORY, BUILD, prepared).store([stored])

    points, _ = qdrant.scroll(prepared, with_payload=True)

    assert [point.id for point in points] == [point_id(BUILD, stored.identity)]
    assert points[0].payload == {
        "repository": sha256("https://github.com/owner/first"),
        "build": str(BUILD),
        "chunk": stored.identity,
        "embedding_input_hash": stored.embedding_input_hash,
    }


@pytest.mark.parametrize("text", ["src/main.py", "", "a" * 63, "A" * 64, "a" * 64 + "\n"])
def test_text_in_place_of_a_hash_is_rejected(
    qdrant: QdrantClient, prepared: str, text: str
) -> None:
    vectors = BuildVectors(qdrant, REPOSITORY, BUILD, prepared)
    good = sha256("x")
    for wrong in (
        ChunkVector(text, good, direction(1.0)),
        ChunkVector(good, text, direction(1.0)),
    ):
        with pytest.raises(ValueError, match="64 lowercase hexadecimal digits"):
            vectors.store([chunk("good", direction(1.0)), wrong])

    assert qdrant.count(prepared).count == 0


def test_point_ids() -> None:
    first = point_id(BUILD, sha256("one"))

    assert first == point_id(BUILD, sha256("one"))
    assert first != point_id(BUILD, sha256("two"))
    assert first != point_id(OTHER_BUILD, sha256("one"))
    # Stored points must be found again, so this value must never change.
    assert first == str(uuid.uuid5(uuid.UUID(int=1), sha256("one")))
    assert uuid.UUID(first).version == 5


@pytest.mark.parametrize(
    ("repository", "build"),
    [
        pytest.param(OTHER_REPOSITORY, OTHER_BUILD, id="other repository"),
        pytest.param(REPOSITORY, OTHER_BUILD, id="other build"),
        # Cannot happen with random build IDs. It shows that the repository is a filter of its own.
        pytest.param(OTHER_REPOSITORY, BUILD, id="other repository with the same build ID"),
    ],
)
def test_search_never_returns_points_of_others(
    qdrant: QdrantClient, prepared: str, repository: RepositoryURL, build: uuid.UUID
) -> None:
    mine = BuildVectors(qdrant, REPOSITORY, BUILD, prepared)
    other = BuildVectors(qdrant, repository, build, prepared)
    mine.store([chunk("mine", direction(0.1, 1.0))])
    # The best possible matches, and more of them than the search may return.
    other.store([chunk(f"other {number}", direction(1.0)) for number in range(20)])

    assert [found.identity for found in mine.search(direction(1.0), 10)] == [sha256("mine")]
    assert sha256("mine") not in {found.identity for found in other.search(direction(1.0), 100)}


def test_build_without_points_finds_nothing(qdrant: QdrantClient, prepared: str) -> None:
    BuildVectors(qdrant, REPOSITORY, BUILD, prepared).store([chunk("one", direction(1.0))])

    for repository, build in [(REPOSITORY, OTHER_BUILD), (OTHER_REPOSITORY, BUILD)]:
        vectors = BuildVectors(qdrant, repository, build, prepared)
        assert vectors.search(direction(1.0), 10) == []


def test_new_build_of_the_same_commit_keeps_the_active_one(
    qdrant: QdrantClient, prepared: str
) -> None:
    """The chunks are the same, but the second build has wrong vectors for them."""
    active = BuildVectors(qdrant, REPOSITORY, BUILD, prepared)
    names = [f"chunk {number}" for number in range(5)]
    active.store([chunk(name, direction(1.0, number)) for number, name in enumerate(names)])
    before = active.search(direction(1.0), 10)

    new = BuildVectors(qdrant, REPOSITORY, OTHER_BUILD, prepared)
    new.store([chunk(name, direction(0.0, 0.0, 1.0), "changed") for name in names])

    assert qdrant.count(prepared).count == 10
    assert active.search(direction(1.0), 10) == before


def test_storing_again_replaces_the_same_points(qdrant: QdrantClient, prepared: str) -> None:
    vectors = BuildVectors(qdrant, REPOSITORY, BUILD, prepared)
    vectors.store([])
    vectors.store([chunk("one", direction(0.0, 1.0)), chunk("two", direction(1.0))])
    vectors.store([chunk("one", direction(1.0))])

    assert qdrant.count(prepared).count == 2
    found = vectors.search(direction(1.0), 10)
    assert [result.similarity for result in found] == pytest.approx([1.0, 1.0])


def test_vector_with_other_dimensions_is_rejected(qdrant: QdrantClient, prepared: str) -> None:
    vectors = BuildVectors(qdrant, REPOSITORY, BUILD, prepared)

    with pytest.raises(VectorStoreError, match="error 400"):
        vectors.store([chunk("one", (1.0, 0.0))])
    with pytest.raises(VectorStoreError, match="error 400"):
        vectors.search((1.0, 0.0), 10)


def test_collection_that_was_not_prepared(qdrant: QdrantClient, collection: str) -> None:
    vectors = BuildVectors(qdrant, REPOSITORY, BUILD, collection)

    with pytest.raises(VectorStoreError, match="error 404"):
        vectors.store([chunk("one", direction(1.0))])
    with pytest.raises(VectorStoreError, match="error 404"):
        vectors.search(direction(1.0), 10)
