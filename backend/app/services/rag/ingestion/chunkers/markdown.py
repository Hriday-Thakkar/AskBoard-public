"""
Markdown chunker: split at headings (levels 1-3, ignoring `#` lines inside code
fences), then hand any oversized section to the fallback chunker. Every chunk
records the exact line range it came from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ...types import Chunk
from .common import MIN_SECTION_WORDS, ChunkContext, EmbedFn, make_chunk, word_count
from .fallback import fallback_spans, size_limit
from .passage import Passage

_ATX_HEADING = re.compile(r"^ {0,3}(#{1,3})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass
class MdSection:
    heading: str  # '' for text before the first heading
    start_line: int  # 1-based, inclusive
    end_line: int  # 1-based, inclusive (trailing blank lines trimmed)


def split_markdown_sections(lines: list[str]) -> list[MdSection]:
    """Split into sections at level 1-3 ATX headings, outside fenced code blocks."""
    starts: list[tuple[int, str]] = []  # (line number, heading text)
    fence: tuple[str, int] | None = None
    for number, line in enumerate(lines, start=1):
        fence_match = _FENCE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = (marker[0], len(marker))
            elif marker[0] == fence[0] and len(marker) >= fence[1]:
                fence = None
            continue
        if fence is not None:
            continue
        heading = _ATX_HEADING.match(line)
        if heading:
            starts.append((number, heading.group(2)))

    sections: list[MdSection] = []
    first_heading_line = starts[0][0] if starts else len(lines) + 1
    if any(line.strip() for line in lines[: first_heading_line - 1]):
        sections.append(MdSection("", 1, first_heading_line - 1))
    for i, (start, heading) in enumerate(starts):
        end = (starts[i + 1][0] - 1) if i + 1 < len(starts) else len(lines)
        sections.append(MdSection(heading, start, end))

    for section in sections:
        while (
            section.end_line > section.start_line
            and not lines[section.end_line - 1].strip()
        ):
            section.end_line -= 1
    return sections


def _merge_small(sections: list[MdSection], lines: list[str]) -> list[MdSection]:
    """Merge sections under MIN_SECTION_WORDS into the following one (or the previous at the end)."""

    def words(sec: MdSection) -> int:
        return word_count(" ".join(lines[sec.start_line - 1 : sec.end_line]))

    merged: list[MdSection] = []
    carry: MdSection | None = None
    for section in sections:
        if carry is not None:
            section = MdSection(section.heading, carry.start_line, section.end_line)
            carry = None
        if words(section) < MIN_SECTION_WORDS:
            carry = section
            continue
        merged.append(section)
    if carry is not None:
        if merged:
            merged[-1] = MdSection(
                merged[-1].heading, merged[-1].start_line, carry.end_line
            )
        else:
            merged.append(carry)
    return merged


async def chunk_markdown(
    text: str, ctx: ChunkContext, cfg: dict, embed: EmbedFn | None = None
) -> list[Chunk]:
    lines = text.splitlines()
    sections = _merge_small(split_markdown_sections(lines), lines)
    limit = size_limit(cfg)

    chunks: list[Chunk] = []
    for section in sections:
        section_lines = lines[section.start_line - 1 : section.end_line]
        if word_count(" ".join(section_lines)) <= limit:
            chunks.append(
                make_chunk(
                    ctx,
                    "\n".join(section_lines),
                    len(chunks),
                    resource_type="repo_markdown",
                    citation_kind="line_range",
                    section=section.heading,
                    line_start=section.start_line,
                    line_end=section.end_line,
                )
            )
            continue

        passage = Passage.from_lines(
            (line, section.start_line + offset)
            for offset, line in enumerate(section_lines)
        )
        for start, end in await fallback_spans(passage, cfg, embed):
            chunks.append(
                make_chunk(
                    ctx,
                    passage.text(start, end),
                    len(chunks),
                    resource_type="repo_markdown",
                    citation_kind="line_range",
                    section=section.heading,
                    line_start=passage.locs[start],
                    line_end=passage.locs[end - 1],
                )
            )
    return chunks
