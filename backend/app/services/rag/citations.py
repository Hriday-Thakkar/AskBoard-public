"""
Turn retrieved chunks into citation objects (docs/design-rag.md section 6.3).

Chunks store primitives only (file-level `source_url` plus a location); the
clickable link is built here, at answer time, so a link format can change
without re-ingesting anything.
"""

from __future__ import annotations

from urllib.parse import quote

from .types import RetrievedChunk

MAX_CITATIONS = 3

_TYPE_LABELS = {
    "syllabus": "Syllabus",
    "schedule": "Schedule",
    "repo_markdown": "Course repository",
    "repo_pdf": "Course repository",
    "historical_qa": "Earlier thread",
}


def encode_text_fragment(text: str) -> str:
    """
    Percent-encode a Text Fragment directive value. `-`, `&` and `,` have
    meaning inside `#:~:text=` and must be escaped too; `quote` leaves `-`.
    """
    return quote(text, safe="").replace("-", "%2D")


def _is_gitlab_blob(url: str) -> bool:
    return "/-/blob/" in url


def _is_http(url: str | None) -> bool:
    return bool(url) and url.lower().startswith(("http://", "https://"))


def _int(metadata: dict, key: str) -> int:
    try:
        return int(metadata.get(key, -1))
    except (TypeError, ValueError):
        return -1


def _file_label(chunk: RetrievedChunk) -> str:
    path = str(chunk.metadata.get("source_path") or "")
    if path:
        return path
    return chunk.source_url.rstrip("/").rsplit("/", 1)[-1] or chunk.source_url


def _location_key(chunk: RetrievedChunk) -> tuple:
    """What makes two citations the same place (for de-duplication)."""
    m = chunk.metadata
    kind = m.get("citation_kind")
    if kind == "line_range":
        return (chunk.source_url, kind, _int(m, "line_start"), _int(m, "line_end"))
    if kind == "page":
        return (chunk.source_url, kind, _int(m, "page"))
    if kind == "thread":
        return (chunk.source_url, kind, _int(m, "thread_id"))
    return (chunk.source_url, kind, m.get("text_fragment") or "")


def build_citation(chunk: RetrievedChunk) -> dict:
    m = chunk.metadata
    kind = str(m.get("citation_kind") or "text_fragment")
    source = chunk.source_url
    url: str | None = source or None
    thread_id: int | None = None
    section = str(m.get("section") or "")

    if kind == "text_fragment":
        fragment = str(m.get("text_fragment") or "")
        if fragment and source:
            url = f"{source}#:~:text={encode_text_fragment(fragment)}"
        type_label = _TYPE_LABELS.get(chunk.resource_type, chunk.resource_type)
        label = f"{type_label} — {section}" if section else type_label
    elif kind == "line_range":
        start, end = _int(m, "line_start"), _int(m, "line_end")
        anchor = f"#L{start}-{end}" if start > 0 and end > 0 else ""
        if _is_gitlab_blob(source):
            # GitLab renders markdown; the plain view is what has line anchors.
            url = f"{source}?plain=1{anchor}"
        else:
            url = f"{source}{anchor}"
        label = f"{_file_label(chunk)}, lines {start}–{end}"
    elif kind == "page":
        page, page_end = _int(m, "page"), _int(m, "page_end")
        base = source.replace("/-/blob/", "/-/raw/", 1) if source else source
        url = f"{base}#page={page}" if page > 0 else base
        pages = f"pp. {page}–{page_end}" if page_end > page else f"p. {page}"
        label = f"{_file_label(chunk)}, {pages}"
    else:  # thread
        kind = "thread"
        url = None
        thread_id = _int(m, "thread_id")
        label = f"Earlier thread: {section}" if section else "Earlier thread"

    return {
        "kind": kind,
        "label": label,
        "url": url,
        "thread_id": thread_id,
        "resource_type": chunk.resource_type,
        "score": round(chunk.similarity_score, 4),
        "clickable": kind == "thread" or _is_http(url),
    }


def build_citations(chunks: list[RetrievedChunk]) -> list[dict]:
    """
    Citations for chunks given best first: de-duplicated by source and location,
    at most MAX_CITATIONS, the highest-scoring one first.
    """
    seen: set[tuple] = set()
    citations: list[dict] = []
    for chunk in chunks:
        key = _location_key(chunk)
        if key in seen:
            continue
        seen.add(key)
        citations.append(build_citation(chunk))
        if len(citations) == MAX_CITATIONS:
            break
    return citations
