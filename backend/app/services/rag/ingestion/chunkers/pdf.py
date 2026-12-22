"""
PDF chunker. A PDF has no reliable structure, so the whole document is one
long passage handed to the fallback chunker; each word remembers its page, so a
chunk reports the page it starts on (and ends on).
"""

from __future__ import annotations

import re
from collections import Counter
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ...types import Chunk
from ..errors import IngestionError
from .common import ChunkContext, EmbedFn, make_chunk
from .fallback import fallback_spans
from .passage import Passage

MAX_PDF_PAGES = 500
# A line repeated (digits ignored) on at least this share of pages is a running
# header/footer ("Course name  3 / 19"), not content.
REPEATED_LINE_SHARE = 0.5
MIN_PAGES_FOR_BOILERPLATE = 4


def _normalize(line: str) -> str:
    return re.sub(r"\d+", "#", line.lower())


def extract_pdf_passage(data: bytes, *, max_pages: int = MAX_PDF_PAGES) -> Passage:
    try:
        reader = PdfReader(BytesIO(data))
        page_count = len(reader.pages)
        if page_count > max_pages:
            raise IngestionError(
                f"The PDF has {page_count} pages; the limit is {max_pages}"
            )
        pages = [
            [
                line.strip()
                for line in (page.extract_text() or "").splitlines()
                if line.strip()
            ]
            for page in reader.pages
        ]
    except (PyPdfError, ValueError, KeyError) as exc:
        raise IngestionError(f"The PDF could not be read: {exc}") from exc

    repeated: set[str] = set()
    if page_count >= MIN_PAGES_FOR_BOILERPLATE:
        counts = Counter(_normalize(line) for lines in pages for line in set(lines))
        repeated = {
            line for line, n in counts.items() if n >= REPEATED_LINE_SHARE * page_count
        }

    passage = Passage.from_lines(
        (line, page_number)
        for page_number, lines in enumerate(pages, start=1)
        for line in lines
        if _normalize(line) not in repeated
    )
    if len(passage) == 0:
        raise IngestionError(
            "The PDF has no extractable text (it may be a scanned document)"
        )
    return passage


async def chunk_pdf(
    passage: Passage, ctx: ChunkContext, cfg: dict, embed: EmbedFn | None = None
) -> list[Chunk]:
    chunks: list[Chunk] = []
    for start, end in await fallback_spans(passage, cfg, embed):
        chunks.append(
            make_chunk(
                ctx,
                passage.text(start, end),
                len(chunks),
                resource_type="repo_pdf",
                citation_kind="page",
                page=passage.locs[start],
                page_end=passage.locs[end - 1],
            )
        )
    return chunks
