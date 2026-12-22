"""
The vector store: one ChromaDB collection per (course, ingestion profile)
(docs/design-rag.md sections 4.4 and 7.2).

Ingestion writes through `upsert_chunks` / `delete_resource` / `count` /
`drop_collection` (bound by `ingestion/backends.py`); answering reads through
`query`. Collection names come from `ingestion.profiles.collection_name`.
"""

from __future__ import annotations

from chromadb.api import ClientAPI

from .clients import chroma
from .ingestion.profiles import collection_name
from .types import Chunk, RetrievedChunk


async def upsert_chunks(
    course_id: int,
    profile: str,
    chunks: list[Chunk],
    embeddings: list[list[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("chunks and embeddings differ in length")
    if not chunks:
        return
    name = collection_name(course_id, profile)

    def write(client: ClientAPI) -> None:
        collection = chroma.get_or_create(client, name)
        step = chroma.max_batch_size(client)
        for start in range(0, len(chunks), step):
            batch = chunks[start : start + step]
            collection.upsert(
                ids=[c.id for c in batch],
                documents=[c.text for c in batch],
                metadatas=[dict(c.metadata) for c in batch],
                embeddings=embeddings[start : start + step],
            )

    await chroma.run(write)


def _resource_filter(
    resource_id: int, generation_ne: int | None, generation_eq: int | None
) -> dict:
    clauses: list[dict] = [{"resource_id": resource_id}]
    if generation_ne is not None:
        clauses.append({"generation": {"$ne": generation_ne}})
    if generation_eq is not None:
        clauses.append({"generation": generation_eq})
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


async def delete_resource(
    course_id: int,
    profile: str,
    resource_id: int,
    *,
    generation_ne: int | None = None,
    generation_eq: int | None = None,
) -> None:
    """Delete a resource's chunks: all, all but one generation, or one generation."""
    name = collection_name(course_id, profile)
    where = _resource_filter(resource_id, generation_ne, generation_eq)

    def delete(client: ClientAPI) -> None:
        collection = chroma.get_existing(client, name)
        if collection is not None:
            collection.delete(where=where)

    await chroma.run(delete)


async def count(course_id: int, profile: str, resource_id: int) -> int:
    """Live number of a resource's chunks in a profile's collection."""
    name = collection_name(course_id, profile)

    def count_ids(client: ClientAPI) -> int:
        collection = chroma.get_existing(client, name)
        if collection is None:
            return 0
        return len(
            collection.get(where={"resource_id": resource_id}, include=[])["ids"]
        )

    return await chroma.run(count_ids)


async def drop_collection(course_id: int, profile: str) -> None:
    name = collection_name(course_id, profile)

    def drop(client: ClientAPI) -> None:
        if chroma.get_existing(client, name) is not None:
            client.delete_collection(name=name)

    await chroma.run(drop)


async def query(
    course_id: int, profile: str, vector: list[float], n: int
) -> list[RetrievedChunk]:
    """
    The `n` nearest chunks, best first, with similarity = 1 - cosine distance.
    Unfiltered: the threshold is applied by the caller. A profile with no
    collection yet returns nothing.
    """
    name = collection_name(course_id, profile)

    def search(client: ClientAPI) -> dict | None:
        collection = chroma.get_existing(client, name)
        if collection is None:
            return None
        return collection.query(
            query_embeddings=[vector],
            n_results=n,
            include=["documents", "metadatas", "distances"],
        )

    result = await chroma.run(search)
    if not result or not result["ids"]:
        return []
    hits = []
    for chunk_id, text, metadata, distance in zip(
        result["ids"][0],
        result["documents"][0],
        result["metadatas"][0],
        result["distances"][0],
        strict=True,
    ):
        hits.append(
            RetrievedChunk(
                id=chunk_id,
                resource_type=str(metadata.get("resource_type", "")),
                source_url=str(metadata.get("source_url", "")),
                similarity_score=round(1.0 - float(distance), 6),
                text=text or "",
                metadata=dict(metadata),
            )
        )
    return hits
