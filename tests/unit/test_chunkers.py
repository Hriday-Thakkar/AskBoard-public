"""
Unit tests for the ingestion chunkers (docs/design-rag.md section 8.2): the
sliding window, the semantic chunker, and the markdown / HTML / PDF / Q&A
chunkers, including runs over the real files in eval/sample_data.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
from pypdf import PdfWriter

from app.services.rag.ingestion.chunkers.common import ChunkContext
from app.services.rag.ingestion.chunkers.fallback import (
    size_limit,
    validate_chunking_config,
    validate_strategy,
)
from app.services.rag.ingestion.chunkers.html import (
    chunk_html,
    html_to_sections,
    make_text_fragment,
)
from app.services.rag.ingestion.chunkers.markdown import chunk_markdown, split_markdown_sections
from app.services.rag.ingestion.chunkers.passage import Passage
from app.services.rag.ingestion.chunkers.pdf import chunk_pdf, extract_pdf_passage
from app.services.rag.ingestion.chunkers.qa import (
    chunk_threads,
    thread_answer_text,
    thread_qualifies,
)
from app.services.rag.ingestion.chunkers.semantic import semantic_spans
from app.services.rag.ingestion.chunkers.sliding import sliding_spans
from app.services.rag.ingestion.errors import IngestionError

SAMPLE = Path(__file__).resolve().parents[2] / "eval" / "sample_data"
SLIDING = {"strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40}


def ctx(url="https://example.com/page", path="", resource_id=1):
    return ChunkContext(
        course_id=1, resource_id=resource_id, profile="sliding-window", generation=1,
        source_url=url, source_path=path,
    )  # fmt: skip


def words(text: str) -> list[str]:
    return text.split()


# --------------------------------------------------------------------------
# Sliding window
# --------------------------------------------------------------------------


def test_a_short_passage_is_one_window():
    assert sliding_spans(100, 160, 40) == [(0, 100)]
    assert sliding_spans(160, 160, 40) == [(0, 160)]


def test_windows_overlap_and_the_last_one_ends_at_the_end():
    spans = sliding_spans(400, 160, 40)
    assert spans == [(0, 160), (120, 280), (240, 400)]
    for (_, prev_end), (next_start, _) in zip(spans, spans[1:]):
        assert prev_end - next_start == 40


def test_every_word_is_covered_exactly_through_the_overlap():
    n = 1003
    covered = set()
    for start, end in sliding_spans(n, 160, 40):
        covered.update(range(start, end))
    assert covered == set(range(n))


def test_no_window_is_only_a_copy_of_the_tail_of_the_previous_one():
    for n in range(161, 700, 13):
        spans = sliding_spans(n, 160, 40)
        assert spans[-1][1] == n
        for (a_start, a_end), (b_start, b_end) in zip(spans, spans[1:]):
            assert b_end > a_end


def test_invalid_window_settings_are_rejected():
    with pytest.raises(ValueError):
        sliding_spans(100, 0, 0)
    with pytest.raises(ValueError):
        sliding_spans(100, 50, 50)
    with pytest.raises(ValueError):
        sliding_spans(100, 50, -1)
    assert sliding_spans(0, 50, 10) == []


# --------------------------------------------------------------------------
# Passage
# --------------------------------------------------------------------------


def test_passage_text_restores_line_breaks():
    passage = Passage.from_lines([("alpha beta gamma", 1), ("", 2), ("delta epsilon", 3)])
    assert passage.words == ["alpha", "beta", "gamma", "delta", "epsilon"]
    assert passage.locs == [1, 1, 1, 3, 3]
    assert passage.text(0, 5) == "alpha beta gamma\ndelta epsilon"
    assert passage.text(1, 4) == "beta gamma\ndelta"


def test_units_split_on_sentences_and_lines_and_merge_tiny_ones():
    passage = Passage.from_lines(
        [
            ("The first sentence is long enough. The second one is also fine.", 1),
            ("Short.", 2),
            ("A third line with several words in it.", 3),
        ]
    )
    units = passage.units()
    texts = [passage.text(s, e) for s, e in units]
    assert texts[0] == "The first sentence is long enough."
    assert texts[1] == "The second one is also fine."
    # "Short." has fewer than 4 words, so it is merged into the next unit.
    assert texts[2] == "Short.\nA third line with several words in it."
    assert sum(e - s for s, e in units) == len(passage)


def test_a_trailing_tiny_unit_joins_the_previous_unit():
    passage = Passage.from_lines([("This line has plenty of words in it.", 1), ("The end.", 2)])
    units = passage.units()
    assert len(units) == 1 and units[0] == (0, len(passage))


# --------------------------------------------------------------------------
# Semantic chunker (with a stub embedder: topic keyword -> unit vector)
# --------------------------------------------------------------------------

TOPICS = {"cat": [1.0, 0.0, 0.0], "dog": [0.0, 1.0, 0.0], "car": [0.0, 0.0, 1.0]}


async def topic_embed(texts):
    vectors = []
    for text in texts:
        for keyword, vector in TOPICS.items():
            if keyword in text:
                vectors.append(vector)
                break
        else:
            vectors.append([0.1, 0.1, 0.1])
    return vectors


def topic_passage(sentences):
    return Passage.from_lines([(s, i + 1) for i, s in enumerate(sentences)])


async def test_semantic_chunker_splits_where_the_topic_changes():
    passage = topic_passage(
        [
            "The cat sat on the warm mat today.",
            "Another cat slept on the same mat.",
            "A dog barked loudly at the mailman.",
            "The dog ran around the yard twice.",
        ]
    )
    spans = await semantic_spans(
        passage, similarity_threshold=0.5, max_chunk_size=100, fallback_overlap=5, embed=topic_embed
    )
    assert [passage.text(s, e) for s, e in spans] == [
        "The cat sat on the warm mat today.\nAnother cat slept on the same mat.",
        "A dog barked loudly at the mailman.\nThe dog ran around the yard twice.",
    ]


async def test_a_high_threshold_keeps_every_unit_separate_and_a_low_one_merges_all():
    passage = topic_passage(
        ["The cat sat on the warm mat.", "A dog barked at the mailman.", "A car drove down the road."]
    )
    strict = await semantic_spans(
        passage, similarity_threshold=0.9, max_chunk_size=100, fallback_overlap=5, embed=topic_embed
    )
    loose = await semantic_spans(
        passage, similarity_threshold=-1.0, max_chunk_size=100, fallback_overlap=5, embed=topic_embed
    )
    assert len(strict) == 3
    assert len(loose) == 1


async def test_a_coherent_span_over_the_cap_is_windowed_not_truncated():
    sentence = "The cat sat on the warm mat and purred happily all afternoon long."  # 13 words
    passage = topic_passage([sentence] * 10)  # one coherent topic, 130 words
    spans = await semantic_spans(
        passage, similarity_threshold=0.5, max_chunk_size=40, fallback_overlap=10, embed=topic_embed
    )
    assert spans == sliding_spans(130, 40, 10)
    covered = set()
    for start, end in spans:
        assert end - start <= 40
        covered.update(range(start, end))
    assert covered == set(range(130))  # nothing was dropped


async def test_semantic_chunker_embeds_in_batches():
    calls = []

    async def counting_embed(texts):
        calls.append(len(texts))
        return [[1.0, 0.0, 0.0] for _ in texts]

    passage = topic_passage([f"This is sentence number {i} of the passage text." for i in range(70)])
    await semantic_spans(
        passage, similarity_threshold=0.5, max_chunk_size=1000, fallback_overlap=0, embed=counting_embed
    )
    assert calls == [32, 32, 6]


def test_strategy_configs_are_validated():
    validate_strategy(SLIDING)
    validate_strategy({"strategy": "semantic", "similarity_threshold": 0.5, "max_chunk_size": 180, "fallback_overlap": 30})
    for bad in (
        {"strategy": "mystery"},
        {"strategy": "sliding_window", "chunk_size": 100, "chunk_overlap": 100},
        {"strategy": "sliding_window", "chunk_size": "big", "chunk_overlap": 0},
        {"strategy": "semantic", "similarity_threshold": 3, "max_chunk_size": 180, "fallback_overlap": 30},
        {"strategy": "semantic", "similarity_threshold": 0.5, "max_chunk_size": 20, "fallback_overlap": 20},
    ):
        with pytest.raises(ValueError):
            validate_strategy(bad)


def test_a_whole_chunking_config_needs_every_chunk_type():
    good = {
        "syllabus": SLIDING, "schedule": SLIDING, "repo_markdown": SLIDING,
        "repo_pdf": SLIDING, "historical_qa": None,
    }  # fmt: skip
    validate_chunking_config(good)
    with pytest.raises(ValueError):
        validate_chunking_config({k: v for k, v in good.items() if k != "repo_pdf"})
    with pytest.raises(ValueError):
        validate_chunking_config({**good, "historical_qa": SLIDING})
    assert size_limit(SLIDING) == 160
    assert size_limit({"strategy": "semantic", "similarity_threshold": 0.5, "max_chunk_size": 180, "fallback_overlap": 30}) == 180


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

MD = """Intro text before any heading that is long enough to stand alone as its own section here.

# Title

## Setup

Run the install command first and then verify the services are all healthy before moving on to the next step.

```bash
# this is a comment, not a heading
docker compose up
```

More setup text that follows the code block and keeps going for a few more words so that it is big.

## Usage

Use it. Short.

## Details

Details about the usage of the thing with enough words in this section to count as a real section by itself.
"""


def test_headings_inside_code_fences_do_not_split_sections():
    lines = MD.splitlines()
    headings = [s.heading for s in split_markdown_sections(lines)]
    assert "this is a comment, not a heading" not in headings
    assert headings == ["", "Title", "Setup", "Usage", "Details"]


async def test_markdown_sections_report_exact_line_ranges():
    lines = MD.splitlines()
    chunks = await chunk_markdown(MD, ctx(path="docs/guide.md"), SLIDING)
    for chunk in chunks:
        start, end = chunk.metadata["line_start"], chunk.metadata["line_end"]
        assert chunk.text == "\n".join(lines[start - 1 : end])
        assert chunk.metadata["citation_kind"] == "line_range"
        assert chunk.metadata["resource_type"] == "repo_markdown"
    setup = next(c for c in chunks if c.metadata["section"] == "Setup")
    assert "docker compose up" in setup.text


async def test_tiny_sections_are_merged_into_the_following_one():
    chunks = await chunk_markdown(MD, ctx(), SLIDING)
    sections = [c.metadata["section"] for c in chunks]
    assert "Title" not in sections  # a heading-only section folded into "Setup"
    setup = next(c for c in chunks if c.metadata["section"] == "Setup")
    assert setup.text.startswith("# Title")
    assert "Usage" not in sections  # "Use it. Short." is under 15 words and folds into "Details"
    details = next(c for c in chunks if c.metadata["section"] == "Details")
    assert "Use it. Short." in details.text


async def test_oversized_sections_are_windowed_with_exact_lines():
    body = "\n".join(f"Line {i} has exactly eight words in it." for i in range(1, 61))  # 480 words
    text = f"# Big\n\n{body}\n"
    lines = text.splitlines()
    chunks = await chunk_markdown(text, ctx(), SLIDING)
    assert len(chunks) == 4
    for chunk in chunks:
        assert len(chunk.text.split()) <= 160
        start, end = chunk.metadata["line_start"], chunk.metadata["line_end"]
        source_words = " ".join(lines[start - 1 : end]).split()
        chunk_words = chunk.text.split()
        joined = " ".join(source_words)
        assert " ".join(chunk_words) in joined  # a contiguous run of that line range
        assert source_words[0] == chunk_words[0] or start == chunk.metadata["line_start"]
    # consecutive windows overlap by 40 words
    first, second = (c.text.split() for c in chunks[:2])
    assert first[-40:] == second[:40]


async def test_a_file_without_headings_is_one_section():
    text = "Just some plain text with no headings at all, but enough words to be kept as a section."
    chunks = await chunk_markdown(text, ctx(), SLIDING)
    assert len(chunks) == 1 and chunks[0].metadata["section"] == ""


async def test_chunk_ids_and_metadata_follow_the_contract():
    chunks = await chunk_markdown(MD, ctx(path="docs/guide.md", resource_id=9), SLIDING)
    assert chunks[0].id == "9:docs/guide.md:0:g1"
    assert chunks[1].id == "9:docs/guide.md:1:g1"
    expected_keys = {
        "course_id", "resource_id", "resource_type", "source_url", "source_path", "citation_kind",
        "section", "text_fragment", "line_start", "line_end", "page", "page_end", "thread_id",
        "commit_sha", "chunk_index", "generation", "profile",
    }  # fmt: skip
    assert set(chunks[0].metadata) == expected_keys
    assert chunks[0].metadata["page"] == -1 and chunks[0].metadata["thread_id"] == -1
    assert all(isinstance(v, (str, int, float, bool)) for v in chunks[0].metadata.values())


async def test_real_markdown_files_chunk_with_valid_line_ranges():
    for path in sorted((SAMPLE / "repo").rglob("*.md")):
        text = path.read_text()
        lines = text.splitlines()
        chunks = await chunk_markdown(text, ctx(path=path.name), SLIDING)
        assert chunks, path
        for chunk in chunks:
            start, end = chunk.metadata["line_start"], chunk.metadata["line_end"]
            assert 1 <= start <= end <= len(lines)
            assert len(chunk.text.split()) <= 160 or "\n" in chunk.text
            window = " ".join(" ".join(lines[start - 1 : end]).split())
            assert " ".join(chunk.text.split()) in window, (path.name, start, end)


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

PAGE = """<!doctype html><html><head><title>Course</title><script>var x = 1;</script></head>
<body>
<a class="sr-only" href="#main">Skip to main content</a>
<header><nav><a href="/">Home</a> <a href="/syllabus">Syllabus</a></nav></header>
<main>
<h1>Syllabus</h1>
<h2>Late Policy</h2>
<p>Each student has <b>5 slip days</b> for the semester. Slip days waive the late deduction but never move the hard cutoff.</p>
<ul><li>Slip days apply to P1&ndash;P4 only, never to the final project or to any exam in the course.</li>
<li>Once the bank is empty each extra late day costs ten percentage points of the grade.</li></ul>
<h2>Schedule</h2>
<h3>Week one</h3>
<p>The first week covers the introduction to the course, the tools you will need, and the expectations for the semester ahead.</p>
<table><tr><th>Day</th><th>Topic</th></tr><tr><td>Tue</td><td>Intro to Claude Code and the workflow we use</td></tr></table>
<h3>Week two</h3>
<p>The second week goes deeper into practical use of the tools, with several hands-on examples and a short quiz at the end.</p>
</main>
<footer>Copyright notice that should never be indexed.</footer>
</body></html>"""


def test_page_chrome_is_stripped():
    sections = html_to_sections(PAGE)
    text = "\n".join(s.text() for s in sections)
    assert "Skip to main content" not in text
    assert "Home" not in text
    assert "Copyright notice" not in text
    assert "var x" not in text


def test_sections_follow_h2_and_h3_headings_with_the_parent_in_the_h3_line():
    sections = html_to_sections(PAGE)
    assert [s.heading for s in sections][-2:] == ["Week one", "Week two"]
    week_one = next(s for s in sections if s.heading == "Week one")
    assert week_one.lines[0] == "Schedule — Week one"  # the bare "Schedule" heading was folded in
    assert "Tue | Intro to Claude Code and the workflow we use" in week_one.lines


def test_inline_markup_does_not_break_sentences():
    late = next(s for s in html_to_sections(PAGE) if s.heading == "Late Policy")
    assert any(line.startswith("Each student has 5 slip days for the semester.") for line in late.lines)
    assert "P1–P4" in late.text()


def test_a_page_with_no_readable_text_is_rejected():
    with pytest.raises(IngestionError, match="no readable text"):
        html_to_sections("<html><body><div id='root'></div><script>render()</script></body></html>")


def test_text_fragments_are_one_sentence_and_not_too_long():
    assert make_text_fragment(["Each student has 5 slip days. Another sentence follows."]) == (
        "Each student has 5 slip days."
    )
    assert make_text_fragment(["Too short.", "But this second block is long enough to use."]) == (
        "But this second block is long enough to use."
    )
    long_line = "word " * 60
    fragment = make_text_fragment([long_line])
    assert len(fragment) <= 100 and fragment.endswith("word")
    assert make_text_fragment(["Hi.", "Yes."]) == ""
    assert make_text_fragment([]) == ""


async def test_html_chunks_carry_citation_data():
    chunks = await chunk_html(PAGE, ctx("https://example.com/syllabus"), "syllabus", SLIDING)
    late = next(c for c in chunks if c.metadata["section"] == "Late Policy")
    assert late.metadata["citation_kind"] == "text_fragment"
    assert late.metadata["resource_type"] == "syllabus"
    assert late.metadata["source_url"] == "https://example.com/syllabus"
    assert late.metadata["text_fragment"].startswith("Each student has 5 slip days")
    assert "Late Policy\nEach student has 5 slip days" in late.text


async def test_oversized_html_sections_are_windowed():
    paragraph = " ".join(f"word{i}" for i in range(398))  # plus the 2-word heading = 400 words
    page = f"<main><h2>Long section</h2><p>{paragraph}</p></main>"
    chunks = await chunk_html(page, ctx(), "schedule", SLIDING)
    assert len(chunks) == 3
    assert all(c.metadata["section"] == "Long section" for c in chunks)
    assert all(len(c.text.split()) <= 160 for c in chunks)
    assert chunks[0].text.startswith("Long section\n")
    assert chunks[1].metadata["text_fragment"].startswith("word")  # mid-section window


async def test_real_syllabus_and_schedule_pages_are_cleaned_and_findable():
    syllabus = await chunk_html(
        (SAMPLE / "web" / "syllabus.html").read_bytes(), ctx("eval/sample_data/web/syllabus.html"), "syllabus", SLIDING
    )
    schedule = await chunk_html(
        (SAMPLE / "web" / "schedule.html").read_bytes(), ctx("eval/sample_data/web/schedule.html"), "schedule", SLIDING
    )
    for chunks in (syllabus, schedule):
        assert chunks
        assert all(len(c.text.split()) <= 160 for c in chunks)
        assert not any("Skip to main content" in c.text for c in chunks)
        assert not any(re.search(r"</?(p|div|li|ul|span|a|b|td|tr|h\d)\b", c.text) for c in chunks)
    assert any("5 slip days" in c.text and "hard cutoff" in c.text for c in syllabus)
    assert any("closed-AI" in c.text for c in syllabus)
    lecture_13 = [c for c in schedule if "Lecture 13" in c.text]
    assert lecture_13 and "Ollama" in lecture_13[0].text


async def test_the_semantic_strategy_works_on_html_with_a_stub_embedder():
    paragraph = " ".join(["The cat sat on the mat and purred."] * 30) + " " + " ".join(
        ["A dog barked at the mailman."] * 30
    )
    page = f"<main><h2>Animals</h2><p>{paragraph}</p></main>"
    cfg = {"strategy": "semantic", "similarity_threshold": 0.5, "max_chunk_size": 400, "fallback_overlap": 20}
    chunks = await chunk_html(page, ctx(), "syllabus", cfg, embed=topic_embed)
    assert len(chunks) == 2
    assert "dog" not in chunks[0].text and "cat" not in chunks[1].text


async def test_semantic_chunking_without_an_embedder_is_an_error():
    paragraph = "The cat sat on the mat. " * 100
    cfg = {"strategy": "semantic", "similarity_threshold": 0.5, "max_chunk_size": 50, "fallback_overlap": 10}
    with pytest.raises(IngestionError, match="embedding function"):
        await chunk_html(f"<main><h2>Cats</h2><p>{paragraph}</p></main>", ctx(), "syllabus", cfg)


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------


def test_the_sample_pdf_is_read_with_page_numbers_and_without_running_footers():
    passage = extract_pdf_passage((SAMPLE / "repo" / "lecture-10" / "slides.pdf").read_bytes())
    assert min(passage.locs) == 1 and max(passage.locs) == 19
    text = passage.text(0, len(passage))
    assert "Temperature" in text
    assert "1 / 19" not in text and "7 / 19" not in text  # page counters removed
    assert text.count("AI-Assisted Software Development and Intelligent") <= 1  # footer removed


async def test_pdf_chunks_report_the_page_they_start_and_end_on():
    passage = extract_pdf_passage((SAMPLE / "repo" / "lecture-10" / "slides.pdf").read_bytes())
    chunks = await chunk_pdf(passage, ctx("deck.pdf", "lecture-10/slides.pdf", 3), SLIDING)
    assert len(chunks) > 3
    assert all(len(c.text.split()) <= 160 for c in chunks)
    for chunk in chunks:
        assert chunk.metadata["citation_kind"] == "page"
        assert 1 <= chunk.metadata["page"] <= chunk.metadata["page_end"] <= 19
    pages = [c.metadata["page"] for c in chunks]
    assert pages == sorted(pages)
    determinism = [c.text for c in await chunk_pdf(passage, ctx("deck.pdf", "lecture-10/slides.pdf", 3), SLIDING)]
    assert determinism == [c.text for c in chunks]


def test_a_blank_pdf_is_reported_as_unreadable_text():
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(IngestionError, match="no extractable text"):
        extract_pdf_passage(buffer.getvalue())


def test_bytes_that_are_not_a_pdf_are_rejected():
    with pytest.raises(IngestionError, match="could not be read"):
        extract_pdf_passage(b"definitely not a pdf")


def test_a_pdf_over_the_page_limit_is_rejected():
    writer = PdfWriter()
    for _ in range(5):
        writer.add_blank_page(width=100, height=100)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(IngestionError, match="page"):
        extract_pdf_passage(buffer.getvalue(), max_pages=3)


# --------------------------------------------------------------------------
# Historical Q&A
# --------------------------------------------------------------------------


def post(body, kind="ANSWER", accepted=False, role="STAFF"):
    return {"body": body, "kind": kind, "is_accepted": accepted, "author_role": role}


def test_threads_qualify_when_accepted_or_closed():
    assert thread_qualifies("OPEN", [post("a", accepted=True)])
    assert thread_qualifies("CLOSED", [post("a")])
    assert not thread_qualifies("OPEN", [post("a")])
    assert not thread_qualifies("OPEN", [])


def test_the_accepted_answer_wins_over_other_answers():
    posts = [post("first"), post("the good one", accepted=True), post("third")]
    assert thread_answer_text(posts) == "the good one"


def test_without_an_accepted_answer_human_answers_are_joined_and_ai_is_excluded():
    posts = [
        post("staff answer"),
        post("peer answer", role="STUDENT"),
        post("unreviewed machine answer", role="AI"),
        post("a follow-up", kind="FOLLOWUP"),
    ]
    assert thread_answer_text(posts) == "staff answer\n---\npeer answer"


def test_an_accepted_ai_answer_is_allowed_because_a_human_reviewed_it():
    assert thread_answer_text([post("reviewed", accepted=True, role="AI")]) == "reviewed"


def test_a_closed_thread_with_only_an_ai_answer_has_no_usable_answer():
    assert thread_answer_text([post("machine only", role="AI")]) == ""


def test_thread_chunks_are_atomic_and_cite_the_thread():
    threads = [
        {"thread_id": 12, "title": "How do I reset?", "body": "It is stuck.", "answer_text": "Run down -v."},
        {"thread_id": 13, "title": "No answer here", "body": "Hmm", "answer_text": ""},
    ]
    chunks = chunk_threads(threads, ctx(resource_id=5))
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.text == "Q: How do I reset?\nIt is stuck.\nA: Run down -v."
    assert chunk.metadata["thread_id"] == 12
    assert chunk.metadata["citation_kind"] == "thread"
    assert chunk.metadata["source_url"] == "/student/questions/12"
    assert chunk.metadata["section"] == "How do I reset?"
    assert chunk.id == "5::0:g1"
