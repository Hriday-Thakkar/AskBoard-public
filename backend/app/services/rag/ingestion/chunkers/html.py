"""
HTML chunker for the syllabus and schedule pages.

Strip page chrome (navigation, scripts, footers, screen-reader-only text), pull
the readable text out as blocks (paragraphs, list items, table rows), group the
blocks into sections at `h2`/`h3` headings, then hand any oversized section to
the fallback chunker. Each chunk carries a short text snippet that a Text
Fragment link can use to highlight it on the page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from ...types import Chunk
from ..errors import IngestionError
from .common import (
    MIN_SECTION_WORDS,
    ChunkContext,
    EmbedFn,
    collapse_whitespace,
    make_chunk,
    word_count,
)
from .fallback import fallback_spans, size_limit
from .passage import Passage

_DROP_TAGS = (
    "script",
    "style",
    "nav",
    "header",
    "footer",
    "form",
    "noscript",
    "svg",
    "iframe",
    "template",
)
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCK_TAGS = _HEADINGS | {
    "p", "li", "ul", "ol", "dl", "dt", "dd", "pre", "blockquote", "div", "section",
    "article", "main", "aside", "table", "thead", "tbody", "tfoot", "tr", "caption",
    "figure", "figcaption", "details", "summary", "body", "hr",
}  # fmt: skip
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

MIN_READABLE_CHARS = 200
FRAGMENT_MAX_CHARS = 100
FRAGMENT_MIN_WORDS = 4


@dataclass
class HtmlSection:
    heading: str  # display heading ('' for text before the first h2/h3)
    lines: list[str] = field(default_factory=list)  # one entry per block of text
    has_heading_line: bool = False  # lines[0] is the heading itself

    def text(self) -> str:
        return "\n".join(self.lines)


def _has_block_descendant(tag: Tag) -> bool:
    return any(isinstance(d, Tag) and d.name in _BLOCK_TAGS for d in tag.descendants)


def _collect_blocks(node: Tag, out: list[tuple[str, str]]) -> None:
    """Append (kind, text) pairs in document order; kind is a heading tag name or 'p'."""
    pending: list[str] = []

    def flush() -> None:
        text = collapse_whitespace("".join(pending))
        pending.clear()
        if text:
            out.append(("p", text))

    for child in node.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            pending.append(str(child))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name
        if name == "tr":
            flush()
            cells = [
                collapse_whitespace(c.get_text()) for c in child.find_all(["td", "th"])
            ]
            row = " | ".join(c for c in cells if c)
            if row:
                out.append(("p", row))
        elif name in _HEADINGS:
            flush()
            text = collapse_whitespace(child.get_text())
            if text:
                out.append((name, text))
        elif name in _BLOCK_TAGS:
            flush()
            if _has_block_descendant(child):
                _collect_blocks(child, out)
            else:
                text = collapse_whitespace(child.get_text())
                if text:
                    out.append(("p", text))
        elif name == "br":
            pending.append(" ")
        else:  # inline element: keep its text inside the surrounding paragraph
            pending.append(child.get_text())
    flush()


def html_to_sections(html: str | bytes) -> list[HtmlSection]:
    """Parse a page into sections; raises IngestionError if it has no readable text."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(list(_DROP_TAGS)):
        tag.decompose()
    for tag in soup.select(".sr-only"):
        tag.decompose()
    root = soup.find("main") or soup.body or soup

    blocks: list[tuple[str, str]] = []
    _collect_blocks(root, blocks)

    sections: list[HtmlSection] = []
    current: HtmlSection | None = None
    parent_h2 = ""
    for kind, text in blocks:
        if kind == "h2":
            parent_h2 = text
            current = HtmlSection(heading=text, lines=[text], has_heading_line=True)
            sections.append(current)
        elif kind == "h3":
            line = f"{parent_h2} — {text}" if parent_h2 else text
            current = HtmlSection(heading=text, lines=[line], has_heading_line=True)
            sections.append(current)
        else:  # paragraph, or an h1/h4-h6 heading kept inline
            if current is None:
                current = HtmlSection(heading="")
                sections.append(current)
            current.lines.append(text)

    readable = sum(len(line) for section in sections for line in section.lines)
    if readable < MIN_READABLE_CHARS:
        raise IngestionError(
            "The page has no readable text (it may be rendered by JavaScript or sit behind a "
            "login). Use the file upload fallback instead."
        )
    return _merge_small(sections)


def _merge_small(sections: list[HtmlSection]) -> list[HtmlSection]:
    merged: list[HtmlSection] = []
    carry: HtmlSection | None = None
    for section in sections:
        if carry is not None:
            # A bare "Week 3" heading folding into "Week 3 — Tue: ..." adds nothing.
            redundant = (
                len(carry.lines) == 1
                and carry.has_heading_line
                and section.lines
                and section.lines[0].startswith(f"{carry.heading} — ")
            )
            if redundant:
                section = HtmlSection(
                    section.heading, list(section.lines), section.has_heading_line
                )
            else:
                section = HtmlSection(
                    heading=section.heading or carry.heading,
                    lines=carry.lines + section.lines,
                    has_heading_line=carry.has_heading_line,
                )
            carry = None
        if word_count(section.text()) < MIN_SECTION_WORDS:
            carry = section
            continue
        merged.append(section)
    if carry is not None:
        if merged:
            merged[-1].lines.extend(carry.lines)
        else:
            merged.append(carry)
    return merged


def make_text_fragment(lines: list[str]) -> str:
    """
    A snippet for a Text Fragment link: the first sentence (at least 4 words)
    found in one block of text, whitespace-normalized and cut at a word
    boundary to at most 100 characters. '' if no block has one.
    """
    for line in lines:
        for sentence in _SENTENCE_SPLIT.split(collapse_whitespace(line)):
            if word_count(sentence) < FRAGMENT_MIN_WORDS:
                continue
            if len(sentence) <= FRAGMENT_MAX_CHARS:
                return sentence
            cut = sentence[:FRAGMENT_MAX_CHARS].rsplit(" ", 1)[0]
            return cut if word_count(cut) >= FRAGMENT_MIN_WORDS else ""
    return ""


async def chunk_html(
    html: str | bytes,
    ctx: ChunkContext,
    resource_type: str,
    cfg: dict,
    embed: EmbedFn | None = None,
) -> list[Chunk]:
    sections = html_to_sections(html)
    limit = size_limit(cfg)

    chunks: list[Chunk] = []
    for section in sections:
        body_lines = section.lines[1:] if section.has_heading_line else section.lines
        if word_count(section.text()) <= limit:
            chunks.append(
                make_chunk(
                    ctx,
                    section.text(),
                    len(chunks),
                    resource_type=resource_type,
                    citation_kind="text_fragment",
                    section=section.heading,
                    text_fragment=make_text_fragment(body_lines),
                )
            )
            continue

        passage = Passage.from_lines((line, 0) for line in section.lines)
        for start, end in await fallback_spans(passage, cfg, embed):
            text = passage.text(start, end)
            window_lines = text.split("\n")
            if start == 0 and section.has_heading_line:
                window_lines = window_lines[1:]
            chunks.append(
                make_chunk(
                    ctx,
                    text,
                    len(chunks),
                    resource_type=resource_type,
                    citation_kind="text_fragment",
                    section=section.heading,
                    text_fragment=make_text_fragment(window_lines),
                )
            )
    return chunks
