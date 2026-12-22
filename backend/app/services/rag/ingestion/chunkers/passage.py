"""
A `Passage` is a long run of text kept as words, each tagged with a location
(a source line number for markdown, a page number for PDFs, 0 otherwise).

Chunkers choose spans of word indices; the location tags are what let a chunk
that starts mid-section still report an exact line range or page, and the
`line_starts` markers let a chunk's text keep the line breaks of its source
(tables, lists and code blocks stay readable).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

# A word that ends a sentence: terminal punctuation, optionally closed by quotes/brackets.
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*$")

# A unit (sentence or line) shorter than this is merged into its neighbour.
MIN_UNIT_WORDS = 4


@dataclass
class Passage:
    words: list[str] = field(default_factory=list)
    locs: list[int] = field(default_factory=list)
    line_starts: set[int] = field(default_factory=set)

    @classmethod
    def from_lines(cls, lines: Iterable[tuple[str, int]]) -> Passage:
        """Build from (line text, location) pairs; blank lines are skipped."""
        passage = cls()
        for text, loc in lines:
            parts = text.split()
            if not parts:
                continue
            passage.line_starts.add(len(passage.words))
            passage.words.extend(parts)
            passage.locs.extend([loc] * len(parts))
        return passage

    def __len__(self) -> int:
        return len(self.words)

    def text(self, start: int, end: int) -> str:
        """Words [start, end) joined, restoring source line breaks."""
        out: list[str] = []
        for i in range(start, end):
            if i > start:
                out.append("\n" if i in self.line_starts else " ")
            out.append(self.words[i])
        return "".join(out)

    def units(self) -> list[tuple[int, int]]:
        """
        Split into sentence/line units as (start, end) word-index pairs, then
        merge units shorter than MIN_UNIT_WORDS into their neighbour so the
        semantic chunker never embeds a three-word fragment on its own.
        """
        n = len(self.words)
        if n == 0:
            return []
        boundaries = {n}
        boundaries.update(i for i in self.line_starts if i > 0)
        boundaries.update(
            i + 1 for i, w in enumerate(self.words) if _SENTENCE_END.search(w)
        )
        edges = [0] + sorted(boundaries)
        raw = [
            (edges[i], edges[i + 1])
            for i in range(len(edges) - 1)
            if edges[i] < edges[i + 1]
        ]

        merged: list[tuple[int, int]] = []
        carry_start: int | None = None
        for start, end in raw:
            if carry_start is not None:
                start = carry_start
                carry_start = None
            if end - start < MIN_UNIT_WORDS:
                carry_start = start
                continue
            merged.append((start, end))
        if carry_start is not None:
            if merged:
                merged[-1] = (merged[-1][0], n)
            else:
                merged.append((carry_start, n))
        return merged
