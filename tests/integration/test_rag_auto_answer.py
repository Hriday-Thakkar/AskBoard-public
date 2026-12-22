"""
Integration tests for the auto-answer flow (instructions.md T4/T7,
docs/design-rag.md sections 5.2-5.4): a new question in a course with ingested
content gets an AI post, an out-of-scope question gets none, staff can accept
the AI post, and the staff-only retry route refuses what it should.

These need the RAG services (see rag_helpers.py): a missing service fails the
tests with a clear message rather than skipping them.
"""

from __future__ import annotations

import time

import httpx
import pytest

from tests.integration.conftest import login_as_netid
from tests.integration.rag_helpers import SYLLABUS_SOURCE, create_ingested_course, headers

POLL_SECONDS = 240
IN_SCOPE = {
    "title": "How many slip days do we get?",
    "body": "How many slip days does each student get, and what do they cover?",
}
OUT_OF_SCOPE = {
    "title": "Best pizza topping?",
    "body": "What's the best pizza topping for a study group?",
}


def _questions(base_url: str, course_id: int) -> str:
    return f"{base_url}/api/courses/{course_id}/questions"


def _ask(base_url, course_id, token, category_id, text) -> dict:
    r = httpx.post(
        _questions(base_url, course_id),
        json={**text, "category_ids": [category_id]},
        headers=headers(token),
        timeout=30,
    )
    assert r.status_code == 201, r.text
    return r.json()


def _settle(base_url, course_id, token, question_id) -> dict:
    """Poll the thread until the background task has finished."""
    deadline = time.monotonic() + POLL_SECONDS
    while time.monotonic() < deadline:
        r = httpx.get(f"{_questions(base_url, course_id)}/{question_id}", headers=headers(token), timeout=30)
        assert r.status_code == 200, r.text
        thread = r.json()
        if thread["ai_answer_status"] != "PENDING":
            return thread
        time.sleep(2)
    raise AssertionError(f"auto-answer still PENDING after {POLL_SECONDS} s")


def _ai_posts(thread: dict) -> list[dict]:
    return [p for p in thread["posts"] if p["author_role"] == "AI"]


def _retry(base_url, course_id, token, question_id, **extra_headers) -> httpx.Response:
    return httpx.post(
        f"{_questions(base_url, course_id)}/{question_id}/ai-answer",
        headers={**headers(token), **extra_headers},
        timeout=30,
    )


@pytest.fixture(scope="module")
def rag_course(docker_stack, base_url, admin_token) -> int:
    return create_ingested_course(base_url, admin_token)


@pytest.fixture(scope="module")
def rag_category(base_url, admin_token, rag_course) -> int:
    r = httpx.post(
        f"{base_url}/api/courses/{rag_course}/categories",
        json={"name": "General", "description": "Auto-answer tests"},
        headers=headers(admin_token),
        timeout=10,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture(scope="module")
def answered(base_url, admin_token, rag_course, rag_category) -> dict:
    """An in-scope question, asked by a student and settled once for the module."""
    student = login_as_netid(base_url, admin_token, rag_course, "STUDENT")
    created = _ask(base_url, rag_course, student, rag_category, IN_SCOPE)
    return {
        "student": student,
        "created": created,
        "thread": _settle(base_url, rag_course, student, created["id"]),
    }


class TestAnsweredQuestion:
    def test_the_new_thread_starts_pending_and_without_an_ai_post(self, answered):
        created = answered["created"]
        assert created["ai_answer_status"] == "PENDING"
        assert _ai_posts(created) == []

    def test_an_in_scope_question_gets_one_cited_ai_answer(self, answered):
        thread = answered["thread"]
        assert thread["ai_answer_status"] == "POSTED"

        posts = _ai_posts(thread)
        assert len(posts) == 1
        post = posts[0]
        assert post["kind"] == "ANSWER"
        assert post["body"].strip()
        assert post["is_accepted"] is False
        assert post["author"]["display_name"]

        assert post["citations"], "an AI answer must cite what it retrieved"
        assert any(SYLLABUS_SOURCE in (c["url"] or "") for c in post["citations"])
        for citation in post["citations"]:
            assert 0.0 <= citation["score"] <= 1.0
            # Only real web links may be rendered as links (design 6.3); an
            # upload's source label stays plain text.
            if citation["clickable"] and citation["kind"] != "thread":
                assert citation["url"].startswith(("http://", "https://"))
            if not citation["url"] or not citation["url"].startswith(("http://", "https://")):
                assert citation["kind"] == "thread" or citation["clickable"] is False

        meta = post["ai_metadata"]
        assert meta["profile"] == "sliding-window"
        assert meta["model"]
        assert meta["top_score"] >= meta["threshold"]

    def test_the_question_author_and_students_see_the_ai_post(self, base_url, admin_token, rag_course, answered):
        other_student = login_as_netid(base_url, admin_token, rag_course, "STUDENT")
        r = httpx.get(
            f"{_questions(base_url, rag_course)}/{answered['created']['id']}",
            headers=headers(other_student),
            timeout=30,
        )
        assert r.status_code == 200, r.text
        assert len(_ai_posts(r.json())) == 1

    def test_a_student_cannot_accept_the_ai_post(self, base_url, rag_course, answered):
        post_id = _ai_posts(answered["thread"])[0]["id"]
        r = httpx.patch(
            f"{_questions(base_url, rag_course)}/{answered['created']['id']}/posts/{post_id}/accept",
            json={"is_accepted": True},
            headers=headers(answered["student"]),
            timeout=30,
        )
        assert r.status_code == 403, r.text

    def test_staff_can_accept_the_ai_post_and_it_shows_as_verified(self, base_url, admin_token, rag_course, answered):
        staff = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        question_id = answered["created"]["id"]
        post_id = _ai_posts(answered["thread"])[0]["id"]

        r = httpx.patch(
            f"{_questions(base_url, rag_course)}/{question_id}/posts/{post_id}/accept",
            json={"is_accepted": True},
            headers=headers(staff),
            timeout=30,
        )
        assert r.status_code == 200, r.text
        accepted = next(p for p in r.json()["posts"] if p["id"] == post_id)
        assert accepted["is_accepted"] is True
        assert accepted["accepted_by"] is not None
        assert accepted["author_role"] == "AI"
        # Acceptance changes the post, not who wrote it.
        assert accepted["citations"]

    def test_an_answered_question_cannot_be_asked_again(self, base_url, admin_token, rag_course, answered):
        staff = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        r = _retry(base_url, rag_course, staff, answered["created"]["id"])
        assert r.status_code == 409, r.text
        assert "already has an AI answer" in r.json()["message"]


class TestNoAnswer:
    def test_an_out_of_scope_question_is_skipped_with_no_ai_post(self, base_url, admin_token, rag_course, rag_category):
        student = login_as_netid(base_url, admin_token, rag_course, "STUDENT")
        created = _ask(base_url, rag_course, student, rag_category, OUT_OF_SCOPE)
        thread = _settle(base_url, rag_course, student, created["id"])
        assert thread["ai_answer_status"] == "SKIPPED"
        assert _ai_posts(thread) == []

    def test_staff_answers_still_work_when_the_ai_stayed_silent(self, base_url, admin_token, rag_course, rag_category):
        student = login_as_netid(base_url, admin_token, rag_course, "STUDENT")
        staff = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        created = _ask(base_url, rag_course, student, rag_category, OUT_OF_SCOPE)
        _settle(base_url, rag_course, student, created["id"])

        r = httpx.post(
            f"{_questions(base_url, rag_course)}/{created['id']}/posts",
            json={"kind": "ANSWER", "body": "Ask the group."},
            headers=headers(staff),
            timeout=30,
        )
        assert r.status_code == 201, r.text
        assert [p["author_role"] for p in r.json()["posts"]] == ["STAFF"]

    def test_a_course_with_no_ingested_content_never_starts_an_auto_answer(self, base_url, course_id, student_token, category_id):
        created = _ask(base_url, course_id, student_token, category_id, IN_SCOPE)
        assert created["ai_answer_status"] == "NONE"
        time.sleep(2)
        r = httpx.get(f"{_questions(base_url, course_id)}/{created['id']}", headers=headers(student_token), timeout=30)
        assert r.json()["ai_answer_status"] == "NONE"
        assert _ai_posts(r.json()) == []


class TestRetryRoute:
    def test_a_student_gets_403(self, base_url, rag_course, answered):
        r = _retry(base_url, rag_course, answered["student"], answered["created"]["id"])
        assert r.status_code == 403, r.text

    def test_staff_using_the_student_app_gets_403(self, base_url, admin_token, rag_course, answered):
        staff = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        r = _retry(base_url, rag_course, staff, answered["created"]["id"], **{"X-App-Surface": "student"})
        assert r.status_code == 403, r.text

    def test_no_token_gets_401(self, base_url, rag_course, answered):
        r = httpx.post(
            f"{_questions(base_url, rag_course)}/{answered['created']['id']}/ai-answer", timeout=30
        )
        assert r.status_code == 401

    def test_a_closed_thread_is_409(self, base_url, admin_token, rag_course, rag_category):
        student = login_as_netid(base_url, admin_token, rag_course, "STUDENT")
        staff = login_as_netid(base_url, admin_token, rag_course, "STAFF")
        created = _ask(base_url, rag_course, student, rag_category, OUT_OF_SCOPE)
        _settle(base_url, rag_course, student, created["id"])

        r = httpx.post(f"{_questions(base_url, rag_course)}/{created['id']}/close", headers=headers(staff), timeout=30)
        assert r.status_code == 200, r.text
        r = _retry(base_url, rag_course, staff, created["id"])
        assert r.status_code == 409, r.text
        assert "closed" in r.json()["message"]

    def test_a_course_with_no_ingested_content_is_409(self, base_url, course_id, student_token, staff_token, category_id):
        created = _ask(base_url, course_id, student_token, category_id, IN_SCOPE)
        r = _retry(base_url, course_id, staff_token, created["id"])
        assert r.status_code == 409, r.text
        assert "not available" in r.json()["message"]

    def test_a_question_from_another_course_is_404(self, base_url, admin_token, course_id, rag_course, answered):
        staff_elsewhere = login_as_netid(base_url, admin_token, course_id, "STAFF")
        r = _retry(base_url, course_id, staff_elsewhere, answered["created"]["id"])
        assert r.status_code == 404, r.text
