"""
Unit tests for citation building (docs/design-rag.md section 6.3): the four
citation kinds, GitLab link forms, de-duplication and the cap, and which
citations are clickable.
"""

from __future__ import annotations

from app.services.rag.citations import (
    MAX_CITATIONS,
    build_citation,
    build_citations,
    encode_text_fragment,
)
from app.services.rag.types import RetrievedChunk

BLOB = "https://git.doit.wisc.edu/course/repo/-/blob/abc123"


def chunk(
    resource_type: str,
    source_url: str,
    score: float = 0.8,
    chunk_id: str = "1::0:g1",
    **metadata,
) -> RetrievedChunk:
    base = {
        "resource_type": resource_type,
        "source_url": source_url,
        "source_path": "",
        "citation_kind": "text_fragment",
        "section": "",
        "text_fragment": "",
        "line_start": -1,
        "line_end": -1,
        "page": -1,
        "page_end": -1,
        "thread_id": -1,
    }
    base.update(metadata)
    return RetrievedChunk(
        id=chunk_id,
        resource_type=resource_type,
        source_url=source_url,
        similarity_score=score,
        text="text",
        metadata=base,
    )


def test_text_fragment_link_escapes_hyphens_ampersands_and_commas():
    assert encode_text_fragment("late-day policy, rules & more") == (
        "late%2Dday%20policy%2C%20rules%20%26%20more"
    )
    c = build_citation(
        chunk(
            "syllabus",
            "https://example.edu/syllabus",
            section="Late Policy",
            text_fragment="Late work loses 10% per day.",
        )
    )
    assert c["kind"] == "text_fragment"
    assert c["url"] == (
        "https://example.edu/syllabus#:~:text=Late%20work%20loses%2010%25%20per%20day."
    )
    assert c["label"] == "Syllabus — Late Policy"
    assert c["clickable"] is True


def test_text_fragment_without_a_snippet_links_to_the_page():
    c = build_citation(chunk("schedule", "https://example.edu/schedule"))
    assert c["url"] == "https://example.edu/schedule"
    assert c["label"] == "Schedule"


def test_markdown_line_range_uses_gitlab_plain_view():
    c = build_citation(
        chunk(
            "repo_markdown",
            f"{BLOB}/p2/docs/realtime.md",
            citation_kind="line_range",
            source_path="p2/docs/realtime.md",
            line_start=12,
            line_end=30,
        )
    )
    assert c["url"] == f"{BLOB}/p2/docs/realtime.md?plain=1#L12-30"
    assert c["label"] == "p2/docs/realtime.md, lines 12–30"


def test_line_range_on_a_non_gitlab_url_is_a_plain_anchor():
    c = build_citation(
        chunk(
            "repo_markdown",
            "https://example.edu/notes.md",
            citation_kind="line_range",
            line_start=3,
            line_end=9,
        )
    )
    assert c["url"] == "https://example.edu/notes.md#L3-9"


def test_pdf_page_links_to_the_raw_file():
    c = build_citation(
        chunk(
            "repo_pdf",
            f"{BLOB}/lecture-10/slides.pdf",
            citation_kind="page",
            source_path="lecture-10/slides.pdf",
            page=7,
            page_end=8,
        )
    )
    assert c["url"] == (
        "https://git.doit.wisc.edu/course/repo/-/raw/abc123/lecture-10/slides.pdf#page=7"
    )
    assert c["label"] == "lecture-10/slides.pdf, pp. 7–8"


def test_thread_citation_has_no_url_but_is_clickable_in_app():
    c = build_citation(
        chunk(
            "historical_qa",
            "/student/questions/42",
            citation_kind="thread",
            section="Docker won't start",
            thread_id=42,
        )
    )
    assert c["url"] is None
    assert c["thread_id"] == 42
    assert c["clickable"] is True
    assert c["label"] == "Earlier thread: Docker won't start"


def test_upload_without_a_real_url_is_not_clickable():
    c = build_citation(
        chunk(
            "repo_markdown",
            "eval/sample_data/repo/p1-side-scroller/instructions.md",
            citation_kind="line_range",
            line_start=1,
            line_end=5,
        )
    )
    assert c["clickable"] is False


def test_javascript_urls_are_never_clickable():
    c = build_citation(chunk("syllabus", "javascript:alert(1)"))
    assert c["clickable"] is False


def test_citations_are_deduplicated_and_capped_best_first():
    same_place = dict(citation_kind="line_range", line_start=1, line_end=5)
    chunks = [
        chunk("repo_markdown", f"{BLOB}/a.md", 0.9, "a0", **same_place),
        chunk("repo_markdown", f"{BLOB}/a.md", 0.85, "a1", **same_place),
        chunk("repo_markdown", f"{BLOB}/b.md", 0.8, "b0", **same_place),
        chunk("repo_markdown", f"{BLOB}/c.md", 0.7, "c0", **same_place),
        chunk("repo_markdown", f"{BLOB}/d.md", 0.6, "d0", **same_place),
    ]
    citations = build_citations(chunks)
    assert len(citations) == MAX_CITATIONS
    assert [c["url"].split("/")[-1].split("?")[0] for c in citations] == [
        "a.md",
        "b.md",
        "c.md",
    ]
    assert citations[0]["score"] == 0.9
