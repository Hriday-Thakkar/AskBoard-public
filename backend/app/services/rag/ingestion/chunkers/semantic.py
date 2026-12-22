"""
Semantic chunker (docs/design-rag.md section 8.2).

Split a passage into sentence/line units, embed each unit, and grow a chunk
while the next unit stays similar to the chunk so far. A coherent span that is
longer than `max_chunk_size` is never truncated: the sliding-window chunker is
applied to that span alone.
"""

from __future__ import annotations

import math

from .common import EmbedFn
from .passage import Passage
from .sliding import sliding_spans

EMBED_BATCH_SIZE = 32


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


async def embed_all(embed: EmbedFn, texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for i in range(0, len(texts), EMBED_BATCH_SIZE):
        vectors.extend(await embed(texts[i : i + EMBED_BATCH_SIZE]))
    if len(vectors) != len(texts):
        raise ValueError("embedder returned a different number of vectors than texts")
    return vectors


async def semantic_spans(
    passage: Passage,
    *,
    similarity_threshold: float,
    max_chunk_size: int,
    fallback_overlap: int,
    embed: EmbedFn,
) -> list[tuple[int, int]]:
    units = passage.units()
    if not units:
        return []

    vectors = await embed_all(embed, [passage.text(s, e) for s, e in units])

    # 1. Group consecutive units whose similarity to the running centroid stays high.
    spans: list[tuple[int, int]] = []
    span_start, span_end = units[0]
    centroid = list(vectors[0])
    for (start, end), vector in zip(units[1:], vectors[1:]):
        if _cosine(vector, centroid) >= similarity_threshold:
            span_end = end
            centroid = [c + v for c, v in zip(centroid, vector)]
        else:
            spans.append((span_start, span_end))
            span_start, span_end = start, end
            centroid = list(vector)
    spans.append((span_start, span_end))

    # 2. A coherent span over the cap is windowed, never truncated.
    final: list[tuple[int, int]] = []
    for start, end in spans:
        if end - start <= max_chunk_size:
            final.append((start, end))
            continue
        for sub_start, sub_end in sliding_spans(
            end - start, max_chunk_size, fallback_overlap
        ):
            final.append((start + sub_start, start + sub_end))
    return final
