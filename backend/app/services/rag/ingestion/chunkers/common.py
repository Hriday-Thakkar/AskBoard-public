"""Shared helpers for the chunkers: context, metadata and chunk ids."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ...types import Chunk, Metadata

# Embeds a batch of texts with the profile's embedding model.
EmbedFn = Callable[[list[str]], Awaitable[list[list[float]]]]

# A structural section shorter than this many words is merged into the next one.
MIN_SECTION_WORDS = 15


@dataclass(frozen=True)
class ChunkContext:
    """Everything a chunker needs to stamp onto the chunks it produces."""

    course_id: int
    resource_id: int
    profile: str
    generation: int
    source_url: str  # file-level URL, no fragment
    source_path: str = ""
    commit_sha: str = ""


def make_chunk_id(ctx: ChunkContext, chunk_index: int) -> str:
    """Deterministic id: re-ingesting the same content gives the same ids."""
    return f"{ctx.resource_id}:{ctx.source_path}:{chunk_index}:g{ctx.generation}"


def make_metadata(
    ctx: ChunkContext,
    *,
    resource_type: str,
    citation_kind: str,
    chunk_index: int,
    section: str = "",
    text_fragment: str = "",
    line_start: int = -1,
    line_end: int = -1,
    page: int = -1,
    page_end: int = -1,
    thread_id: int = -1,
    source_url: str | None = None,
) -> Metadata:
    """Build the flat metadata dict of design section 6.1."""
    return {
        "course_id": ctx.course_id,
        "resource_id": ctx.resource_id,
        "resource_type": resource_type,
        "source_url": source_url if source_url is not None else ctx.source_url,
        "source_path": ctx.source_path,
        "citation_kind": citation_kind,
        "section": section,
        "text_fragment": text_fragment,
        "line_start": line_start,
        "line_end": line_end,
        "page": page,
        "page_end": page_end,
        "thread_id": thread_id,
        "commit_sha": ctx.commit_sha,
        "chunk_index": chunk_index,
        "generation": ctx.generation,
        "profile": ctx.profile,
    }


def make_chunk(
    ctx: ChunkContext, text: str, chunk_index: int, **metadata_kwargs
) -> Chunk:
    return Chunk(
        id=make_chunk_id(ctx, chunk_index),
        text=text,
        metadata=make_metadata(ctx, chunk_index=chunk_index, **metadata_kwargs),
    )


def word_count(text: str) -> int:
    return len(text.split())


_WHITESPACE = re.compile(r"\s+")


def collapse_whitespace(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()
