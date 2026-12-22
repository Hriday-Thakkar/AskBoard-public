"""
Historical Q&A: one chunk per qualifying thread, never split.

A thread qualifies when it has an accepted post or is closed. Its answer text
is the accepted post, or else the answers a human wrote — AI posts that no
human accepted are excluded so the system never learns from its own unreviewed
output.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ...types import Chunk
from .common import ChunkContext, make_chunk

ANSWER_SEPARATOR = "\n---\n"


def _get(post: Mapping[str, Any] | Any, key: str) -> Any:
    return post[key] if isinstance(post, Mapping) else getattr(post, key)


def thread_qualifies(status: str, posts: Iterable[Any]) -> bool:
    return status == "CLOSED" or any(_get(p, "is_accepted") for p in posts)


def thread_answer_text(posts: Iterable[Any]) -> str:
    """The text a thread contributes as its answer ('' if it has no usable answer)."""
    answers = [p for p in posts if _get(p, "kind") == "ANSWER"]
    accepted = [p for p in answers if _get(p, "is_accepted")]
    if accepted:
        return _get(accepted[0], "body").strip()
    human = [p for p in answers if _get(p, "author_role") != "AI"]
    return ANSWER_SEPARATOR.join(_get(p, "body").strip() for p in human)


def thread_source_url(thread_id: int) -> str:
    return f"/student/questions/{thread_id}"


def chunk_threads(threads: list[dict], ctx: ChunkContext) -> list[Chunk]:
    """
    `threads` is the board snapshot: dicts with thread_id, title, body and
    answer_text. Threads without an answer are skipped.
    """
    chunks: list[Chunk] = []
    for thread in threads:
        answer = (thread.get("answer_text") or "").strip()
        if not answer:
            continue
        text = f"Q: {thread['title']}\n{thread['body'].strip()}\nA: {answer}"
        chunks.append(
            make_chunk(
                ctx,
                text,
                len(chunks),
                resource_type="historical_qa",
                citation_kind="thread",
                section=thread["title"],
                thread_id=thread["thread_id"],
                source_url=thread_source_url(thread["thread_id"]),
            )
        )
    return chunks
