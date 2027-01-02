"""The vectors of one build of one repository."""

import hashlib
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from qdrant_client import QdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue, PointStruct

from app.embeddings.model import Vector
from app.indexing.collection import BUILD_FIELD, COLLECTION, REPOSITORY_FIELD
from app.indexing.qdrant import qdrant_errors
from app.ingestion.repository_url import RepositoryURL

_CHUNK_FIELD = "chunk"
_INPUT_HASH_FIELD = "embedding_input_hash"
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class ChunkVector:
    """The vector of one chunk. Both hashes are those of ADR 0007, as 64 hexadecimal digits."""

    identity: str
    embedding_input_hash: str
    vector: Vector


@dataclass(frozen=True, slots=True)
class SimilarChunk:
    """A search result. PostgreSQL has everything else about the chunk."""

    identity: str
    similarity: float


def point_id(build_id: uuid.UUID, identity: str) -> str:
    """Return the ID of a chunk in one build. Another build of the same commit has other IDs."""
    return str(uuid.uuid5(build_id, identity))


class BuildVectors:
    """Reads and writes the vectors of one build of one repository, and never those of another.

    Both values are needed to create this object, so no request can leave one of them out. The
    collection must have been prepared.
    """

    def __init__(
        self,
        client: QdrantClient,
        repository: RepositoryURL,
        build_id: uuid.UUID,
        collection: str = COLLECTION,
    ) -> None:
        self._client = client
        self._repository = hashlib.sha256(repository.url.encode()).hexdigest()
        self._build_id = build_id
        self._collection = collection

    def store(self, chunks: Sequence[ChunkVector]) -> None:
        """Store vectors and wait until they can be found.

        Storing the same chunks again replaces them with the same points, so this can be repeated
        after an error. One call is one request, and its size is not limited here.

        Raises:
            ValueError: A hash does not have the right form.
            VectorStoreError: Qdrant failed. Some or all of the vectors may be stored.
        """
        if not chunks:
            return
        points = [self._point(chunk) for chunk in chunks]
        with qdrant_errors():
            self._client.upsert(self._collection, points, wait=True)

    def search(self, vector: Vector, limit: int) -> list[SimilarChunk]:
        """Return the chunks of this build that are most similar to a vector, the best one first.

        Raises:
            VectorStoreError: Qdrant failed.
        """
        with qdrant_errors():
            points = self._client.query_points(
                self._collection,
                query=list(vector),
                query_filter=self._filter(),
                limit=limit,
                with_payload=[_CHUNK_FIELD],
            ).points
        return [SimilarChunk((point.payload or {})[_CHUNK_FIELD], point.score) for point in points]

    def _filter(self) -> Filter:
        # "must" means that every condition is required.
        return Filter(
            must=[
                FieldCondition(key=REPOSITORY_FIELD, match=MatchValue(value=self._repository)),
                FieldCondition(key=BUILD_FIELD, match=MatchValue(value=str(self._build_id))),
            ]
        )

    def _point(self, chunk: ChunkVector) -> PointStruct:
        # Anything else here could be a path or source text, which do not belong into Qdrant.
        for value in (chunk.identity, chunk.embedding_input_hash):
            if not _SHA256.fullmatch(value):
                raise ValueError("A hash must have 64 lowercase hexadecimal digits.")
        return PointStruct(
            id=point_id(self._build_id, chunk.identity),
            vector=list(chunk.vector),
            payload={
                REPOSITORY_FIELD: self._repository,
                BUILD_FIELD: str(self._build_id),
                _CHUNK_FIELD: chunk.identity,
                _INPUT_HASH_FIELD: chunk.embedding_input_hash,
            },
        )
