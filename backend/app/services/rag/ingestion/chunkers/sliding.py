"""Fixed-size sliding-window chunker (the baseline fallback chunker)."""

from __future__ import annotations


def sliding_spans(n_words: int, chunk_size: int, overlap: int) -> list[tuple[int, int]]:
    """
    Windows of `chunk_size` words that each start `chunk_size - overlap` words
    after the previous one. Returns (start, end) pairs over word indices; the
    final window ends exactly at `n_words`. A passage that already fits in one
    window is returned whole.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("chunk_overlap must satisfy 0 <= overlap < chunk_size")
    if n_words <= 0:
        return []
    if n_words <= chunk_size:
        return [(0, n_words)]

    step = chunk_size - overlap
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        end = min(start + chunk_size, n_words)
        spans.append((start, end))
        if end == n_words:
            break
        start += step
    return spans
