"""
Integration tests for POST /api/courses/{course_id}/rag/compare (instructions.md
T6, docs/design-rag.md section 7.6): the fixed response contract, the dry-run
guarantee, the threshold gate, error codes, and staff-only access.
"""

from __future__ import annotations

import httpx
import pytest

from tests.integration.conftest import login_as_netid
from tests.integration.rag_helpers import (
    SYLLABUS_SOURCE,
    compare_body,
    create_ingested_course,
    headers,
    rag,
)

TIMEOUT = 240


@pytest.fixture(scope="module")
def rag_course(docker_stack, base_url, admin_token) -> int:
    return create_ingested_course(base_url, admin_token)


def _compare(base_url, course_id, token, **overrides) -> httpx.Response:
    return httpx.post(
        rag(base_url, course_id, "/compare"),
        json=compare_body(**overrides),
        headers=headers(token),
        timeout=TIMEOUT,
    )


def _snapshot(base_url, course_id, token) -> tuple:
    """Everything a compare call must not change: threads, posts and indexed chunks."""
    questions = httpx.get(f"{base_url}/api/courses/{course_id}/questions", headers=headers(token), timeout=30).json()
    resources = httpx.get(rag(base_url, course_id, "/resources"), headers=headers(token), timeout=30).json()
    return (
        len(questions),
        sum(q["post_count"] for q in questions),
        [(i["resource_id"], i["indexed_chunks"], i["generation"]) for r in resources for i in r["ingestions"]],
    )


class TestContract:
    def test_an_in_scope_question_returns_the_full_contract(self, base_url, admin_token, rag_course):
        r = _compare(base_url, rag_course, admin_token)
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body) == {"matched", "retrieved_chunks", "answer", "metrics"}
        assert body["matched"] is True
        assert isinstance(body["answer"], str) and body["answer"].strip()

        chunks = body["retrieved_chunks"]
        assert 1 <= len(chunks) <= 4
        for chunk in chunks:
            assert set(chunk) == {"resource_type", "source_url", "similarity_score", "text"}
            assert chunk["similarity_score"] >= compare_body()["similarity_threshold"]
        scores = [c["similarity_score"] for c in chunks]
        assert scores == sorted(scores, reverse=True)
        # What the harness checks for a retrieval hit.
        assert any(SYLLABUS_SOURCE in c["source_url"] for c in chunks)

        metrics = body["metrics"]
        assert set(metrics) == {"embedding_time_ms", "retrieval_time_ms", "generation_time_ms", "cpu_percent"}
        assert metrics["generation_time_ms"] > 0
        assert 0 <= metrics["cpu_percent"] <= 100 * 64

    def test_a_threshold_above_every_score_is_no_match_and_generates_nothing(self, base_url, admin_token, rag_course):
        r = _compare(base_url, rag_course, admin_token, similarity_threshold=1.0)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["matched"] is False
        assert body["retrieved_chunks"] == []
        assert body["answer"] is None
        assert body["metrics"]["generation_time_ms"] == 0

    def test_an_unrelated_question_is_not_matched(self, base_url, admin_token, rag_course):
        r = _compare(base_url, rag_course, admin_token, question="What's the best pizza topping?")
        assert r.status_code == 200, r.text
        assert r.json()["matched"] is False

    def test_the_system_prompt_is_applied_per_request(self, base_url, admin_token, rag_course):
        r = _compare(
            base_url,
            rag_course,
            admin_token,
            system_prompt="Reply with exactly the single word BANANA and nothing else.",
        )
        assert r.status_code == 200, r.text
        assert "BANANA" in r.json()["answer"].upper()


class TestDryRun:
    def test_compare_creates_no_question_post_or_chunk(self, base_url, admin_token, rag_course):
        before = _snapshot(base_url, rag_course, admin_token)
        for overrides in ({}, {"similarity_threshold": 1.0}):
            assert _compare(base_url, rag_course, admin_token, **overrides).status_code == 200
        assert _snapshot(base_url, rag_course, admin_token) == before


class TestErrors:
    def test_an_unknown_profile_is_404(self, base_url, admin_token, rag_course):
        r = _compare(base_url, rag_course, admin_token, ingestion_profile="never-ingested")
        assert r.status_code == 404, r.text

    def test_a_model_that_is_not_pulled_is_400_never_a_fallback(self, base_url, admin_token, rag_course):
        r = _compare(base_url, rag_course, admin_token, generation_model="not-a-real-model:7b")
        assert r.status_code == 400, r.text
        assert "not-a-real-model:7b" in r.json()["message"]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"similarity_threshold": 1.5},
            {"similarity_threshold": -0.1},
            {"question": ""},
            {"system_prompt": ""},
            {"embedding_model": "sentence-transformers/all-MiniLM-L6-v2"},
        ],
    )
    def test_invalid_bodies_are_422(self, base_url, admin_token, rag_course, overrides):
        r = _compare(base_url, rag_course, admin_token, **overrides)
        assert r.status_code == 422, r.text


class TestAccess:
    def test_a_student_gets_403(self, base_url, admin_token, rag_course):
        token = login_as_netid(base_url, admin_token, rag_course, "STUDENT")
        assert _compare(base_url, rag_course, token).status_code == 403
        assert httpx.get(rag(base_url, rag_course, "/health"), headers=headers(token), timeout=30).status_code == 403

    def test_staff_using_the_student_app_gets_403(self, base_url, admin_token, rag_course):
        token = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        r = httpx.post(
            rag(base_url, rag_course, "/compare"),
            json=compare_body(),
            headers={**headers(token), "X-App-Surface": "student"},
            timeout=TIMEOUT,
        )
        assert r.status_code == 403, r.text

    def test_course_staff_can_compare(self, base_url, admin_token, rag_course):
        token = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        assert _compare(base_url, rag_course, token, similarity_threshold=1.0).status_code == 200

    def test_no_token_gets_401(self, base_url, rag_course):
        r = httpx.post(rag(base_url, rag_course, "/compare"), json=compare_body(), timeout=TIMEOUT)
        assert r.status_code == 401
