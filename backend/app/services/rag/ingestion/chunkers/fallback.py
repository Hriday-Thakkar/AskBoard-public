"""
Layer 2 of chunking: the configurable fallback chunker applied to any section
that is longer than the configured size (and to a whole PDF).

A strategy config is one of:
  {"strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40}
  {"strategy": "semantic", "similarity_threshold": 0.5,
   "max_chunk_size": 180, "fallback_overlap": 30}
Sizes are counted in whitespace-delimited words.
"""

from __future__ import annotations

from ...types import CHUNK_TYPES
from ..errors import IngestionError
from .common import EmbedFn
from .passage import Passage
from .semantic import semantic_spans
from .sliding import sliding_spans


def validate_strategy(cfg: dict) -> None:
    """Raise ValueError if a single strategy config is malformed."""
    strategy = cfg.get("strategy")
    if strategy == "sliding_window":
        size, overlap = cfg.get("chunk_size"), cfg.get("chunk_overlap")
        if not isinstance(size, int) or not isinstance(overlap, int):
            raise ValueError(
                "sliding_window needs integer chunk_size and chunk_overlap"
            )
        if size <= 0 or overlap < 0 or overlap >= size:
            raise ValueError(
                "sliding_window needs chunk_size > 0 and 0 <= chunk_overlap < chunk_size"
            )
    elif strategy == "semantic":
        threshold = cfg.get("similarity_threshold")
        cap, overlap = cfg.get("max_chunk_size"), cfg.get("fallback_overlap")
        if not isinstance(threshold, (int, float)) or not -1.0 <= threshold <= 1.0:
            raise ValueError("semantic needs similarity_threshold between -1 and 1")
        if not isinstance(cap, int) or not isinstance(overlap, int):
            raise ValueError(
                "semantic needs integer max_chunk_size and fallback_overlap"
            )
        if cap <= 0 or overlap < 0 or overlap >= cap:
            raise ValueError(
                "semantic needs max_chunk_size > 0 and 0 <= fallback_overlap < max_chunk_size"
            )
    else:
        raise ValueError(f"unknown chunking strategy: {strategy!r}")


def validate_chunking_config(chunking: dict) -> None:
    """Validate a whole profile `chunking` JSON: one entry per chunk type."""
    if set(chunking) != set(CHUNK_TYPES):
        raise ValueError(
            "chunking must have exactly the keys: " + ", ".join(CHUNK_TYPES)
        )
    for chunk_type, cfg in chunking.items():
        if chunk_type == "historical_qa":
            if cfg is not None:
                raise ValueError(
                    "historical_qa threads are never split; its config must be null"
                )
            continue
        if not isinstance(cfg, dict):
            raise ValueError(f"{chunk_type}: expected a strategy object")
        validate_strategy(cfg)


def size_limit(cfg: dict) -> int:
    """Words above which a section is handed to the fallback chunker."""
    return (
        cfg["chunk_size"]
        if cfg["strategy"] == "sliding_window"
        else cfg["max_chunk_size"]
    )


async def fallback_spans(
    passage: Passage, cfg: dict, embed: EmbedFn | None
) -> list[tuple[int, int]]:
    """Split a passage into (start, end) word spans with the configured strategy."""
    if cfg["strategy"] == "sliding_window":
        return sliding_spans(len(passage), cfg["chunk_size"], cfg["chunk_overlap"])
    if embed is None:
        raise IngestionError("semantic chunking needs an embedding function")
    return await semantic_spans(
        passage,
        similarity_threshold=cfg["similarity_threshold"],
        max_chunk_size=cfg["max_chunk_size"],
        fallback_overlap=cfg["fallback_overlap"],
        embed=embed,
    )
