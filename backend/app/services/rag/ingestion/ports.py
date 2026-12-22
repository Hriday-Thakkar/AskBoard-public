"""
The two backing services ingestion talks to, as small interfaces.

Ingestion depends on these protocols and not on the Infinity / ChromaDB client
code, so it can be tested with in-memory fakes and the clients can change
without touching it. The real implementations are the modules named in
docs/design-rag.md section 7.2 (`clients/infinity.py`, `vector_store.py`);
`backends.py` binds them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..types import Chunk


class Embedder(Protocol):
    async def embed_documents(self, model: str, texts: list[str]) -> list[list[float]]:
        """Embed document texts (no query instruction) with `model`."""

    async def list_models(self) -> list[str]:
        """Model ids the embedding service currently serves."""


class VectorStore(Protocol):
    async def upsert_chunks(
        self,
        course_id: int,
        profile: str,
        chunks: list[Chunk],
        embeddings: list[list[float]],
    ) -> None: ...

    async def delete_resource(
        self,
        course_id: int,
        profile: str,
        resource_id: int,
        *,
        generation_ne: int | None = None,
        generation_eq: int | None = None,
    ) -> None:
        """
        Delete a resource's chunks from a profile collection: all of them, only
        those whose generation differs from `generation_ne`, or only those equal
        to `generation_eq`.
        """

    async def count(self, course_id: int, profile: str, resource_id: int) -> int: ...

    async def drop_collection(self, course_id: int, profile: str) -> None: ...


@dataclass(frozen=True)
class Backends:
    embedder: Embedder
    store: VectorStore
