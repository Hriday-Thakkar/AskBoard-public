"""
Helpers for the RAG answering tests: a course with eval/sample_data ingested
into the baseline profile.

These tests need Infinity, ChromaDB and Ollama (with the baseline model
pulled). If a service is down they FAIL with a clear message instead of
skipping (docs/design-rag.md section 14.2), so a missing capability cannot pass
silently.
"""

from __future__ import annotations

import pathlib
import time
import uuid

import httpx

REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
SAMPLE = REPO_ROOT / "eval" / "sample_data"

PROFILE = "sliding-window"
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
GENERATION_MODEL = "qwen2.5:1.5b"
BASELINE_PROMPT = (
    "Only use the information provided in the tagged context to answer questions. "
    "If the context does not contain enough information to answer, say so rather "
    "than guessing."
)
SYLLABUS_SOURCE = "eval/sample_data/web/syllabus.html"
# Sits well under in-scope matches against the syllabus and well above an
# unrelated question (see the score report in the design doc's evaluation).
TEST_THRESHOLD = 0.35


def headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def rag(base_url: str, course_id: int, path: str = "") -> str:
    return f"{base_url}/api/courses/{course_id}/rag{path}"


def require_rag_services(base_url: str, course_id: int, admin_token: str) -> None:
    r = httpx.get(rag(base_url, course_id, "/health"), headers=headers(admin_token), timeout=30)
    assert r.status_code == 200, f"/rag/health failed: {r.text}"
    health = r.json()
    problems = []
    if not health["infinity"]["ok"] or EMBEDDING_MODEL not in health["infinity"]["models"]:
        problems.append(f"Infinity must be up and serve {EMBEDDING_MODEL}")
    if not health["chroma"]["ok"]:
        problems.append("ChromaDB must be up")
    if not health["ollama"]["ok"] or GENERATION_MODEL not in health["ollama"]["models"]:
        problems.append(f"Ollama must be up with {GENERATION_MODEL} pulled (scripts/pull_models.sh)")
    assert not problems, "RAG services not ready: " + "; ".join(problems)


def create_ingested_course(base_url: str, admin_token: str) -> int:
    """A fresh course with the sample syllabus ingested under the baseline profile."""
    tag = uuid.uuid4().hex[:8]
    r = httpx.post(
        f"{base_url}/api/admin/courses",
        json={"name": f"RAG Test {tag}", "semester": "Test"},
        headers=headers(admin_token),
        timeout=10,
    )
    assert r.status_code == 201, r.text
    course_id = r.json()["id"]
    require_rag_services(base_url, course_id, admin_token)

    r = httpx.post(
        rag(base_url, course_id, "/resources/upload"),
        data={"resource_type": "syllabus", "name": "Syllabus", "source_url": SYLLABUS_SOURCE},
        files={"file": ("syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())},
        headers=headers(admin_token),
        timeout=60,
    )
    assert r.status_code == 201, r.text
    resource_id = r.json()["id"]

    r = httpx.post(
        rag(base_url, course_id, f"/resources/{resource_id}/ingest"),
        json={"profile": PROFILE, "preset": "sliding-window"},
        headers=headers(admin_token),
        timeout=60,
    )
    assert r.status_code == 202, r.text

    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        resources = httpx.get(rag(base_url, course_id, "/resources"), headers=headers(admin_token), timeout=30).json()
        states = [i for res in resources for i in res["ingestions"] if res["id"] == resource_id]
        if states and states[0]["status"] == "DONE":
            assert states[0]["chunk_count"] > 0
            return course_id
        assert not states or states[0]["status"] != "FAILED", f"ingestion failed: {states[0]['error']}"
        time.sleep(2)
    raise AssertionError("ingestion did not finish within 300 s")


def compare_body(**overrides) -> dict:
    body = {
        "question": "How many slip days does each student get, and what do they cover?",
        "ingestion_profile": PROFILE,
        "similarity_threshold": TEST_THRESHOLD,
        "system_prompt": BASELINE_PROMPT,
        "generation_model": GENERATION_MODEL,
    }
    body.update(overrides)
    return body
