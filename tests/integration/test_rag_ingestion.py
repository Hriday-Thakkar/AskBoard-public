"""
Integration tests for resource registration and ingestion management, run
against the live Docker stack. They cover what does not need the embedding and
vector-store services: who may call the routes, what is accepted and refused,
uploads, replacement, deletion, and isolation between courses.
"""
from __future__ import annotations

import io
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest

SAMPLE = Path(__file__).resolve().parents[2] / "eval" / "sample_data"
SYLLABUS_HTML = (SAMPLE / "web" / "syllabus.html").read_bytes()


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def rag(base_url, course_id, path=""):
    return f"{base_url}/api/courses/{course_id}/rag{path}"


def make_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def upload(base_url, course_id, token, *, resource_type="syllabus", name=None, filename="syllabus.html",
           content=SYLLABUS_HTML, source_url=None):  # fmt: skip
    data = {"resource_type": resource_type, "name": name or f"res-{uuid.uuid4().hex[:8]}"}
    if source_url:
        data["source_url"] = source_url
    return httpx.post(
        rag(base_url, course_id, "/resources/upload"),
        data=data,
        files={"file": (filename, content, "application/octet-stream")},
        headers=_headers(token),
        timeout=30.0,
    )


# --------------------------------------------------------------------------
# Access control
# --------------------------------------------------------------------------

STAFF_ROUTES = [
    ("GET", "/resources", None),
    ("POST", "/resources", {"resource_type": "syllabus", "name": "x", "source_url": "https://example.edu/s"}),
    ("DELETE", "/resources/1", None),
    ("POST", "/resources/1/ingest", {"profile": "baseline", "preset": "sliding-window"}),
    ("POST", "/ingest-all", {"profile": "baseline", "preset": "sliding-window"}),
    ("GET", "/profiles", None),
    ("DELETE", "/profiles/baseline", None),
]


@pytest.mark.parametrize("method, path, body", STAFF_ROUTES)
class TestAccessControl:
    def test_a_student_gets_403(self, base_url, course_id, student_token, method, path, body):
        r = httpx.request(method, rag(base_url, course_id, path), json=body, headers=_headers(student_token))
        assert r.status_code == 403, r.text

    def test_a_staff_member_using_the_student_app_gets_403(self, base_url, course_id, staff_token, method, path, body):
        headers = {**_headers(staff_token), "X-App-Surface": "student"}
        r = httpx.request(method, rag(base_url, course_id, path), json=body, headers=headers)
        assert r.status_code == 403, r.text

    def test_no_token_gets_401(self, base_url, course_id, method, path, body):
        r = httpx.request(method, rag(base_url, course_id, path), json=body)
        assert r.status_code == 401, r.text


def test_a_user_outside_the_course_cannot_even_see_that_it_exists(base_url, course_id):
    netid = f"outsider-{uuid.uuid4().hex[:8]}"
    temp = httpx.post(f"{base_url}/api/auth/login", json={"netid": netid}).json()["temp_token"]
    token = httpx.post(f"{base_url}/api/auth/exchange-temp", headers=_headers(temp)).json()["access_token"]
    r = httpx.get(rag(base_url, course_id, "/resources"), headers=_headers(token))
    assert r.status_code == 404


# --------------------------------------------------------------------------
# Registering URL resources
# --------------------------------------------------------------------------


class TestRegisterUrl:
    def test_staff_can_register_a_url_and_it_appears_in_the_list(self, base_url, course_id, staff_token):
        r = httpx.post(
            rag(base_url, course_id, "/resources"),
            json={"resource_type": "syllabus", "name": "Syllabus", "source_url": "http://93.184.216.34/syllabus"},
            headers=_headers(staff_token),
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["source_kind"] == "url" and body["source_url"] == "http://93.184.216.34/syllabus"
        assert body["snapshot_revision"] is None and body["ingestions"] == []  # nothing fetched until ingestion

        listed = httpx.get(rag(base_url, course_id, "/resources"), headers=_headers(staff_token)).json()
        assert [x["id"] for x in listed] == [body["id"]]

    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/computeMetadata/v1/",  # cloud metadata service
            "http://127.0.0.1:8000/api/health",  # the backend itself
            "http://10.0.0.5/internal",
            "http://[::1]/",
            "ftp://example.edu/file",
            "file:///etc/passwd",
            "https://user:secret@example.edu/page",
        ],
    )
    def test_urls_pointing_inside_the_network_or_using_other_schemes_are_refused(self, base_url, course_id, staff_token, url):
        r = httpx.post(
            rag(base_url, course_id, "/resources"),
            json={"resource_type": "schedule", "name": "x", "source_url": url},
            headers=_headers(staff_token),
        )
        assert r.status_code == 422, (url, r.text)

    @pytest.mark.parametrize("url", ["https://evil.example.com/g/p.git", "http://git.doit.wisc.edu/g/p.git", "file:///repo"])
    def test_repositories_must_be_https_on_an_allowed_host(self, base_url, course_id, staff_token, url):
        r = httpx.post(
            rag(base_url, course_id, "/resources"),
            json={"resource_type": "repository", "name": "repo", "source_url": url},
            headers=_headers(staff_token),
        )
        assert r.status_code == 422, (url, r.text)

    def test_duplicates_are_refused(self, base_url, course_id, staff_token):
        body = {"resource_type": "syllabus", "name": "Syllabus", "source_url": "http://93.184.216.34/a"}
        assert httpx.post(rag(base_url, course_id, "/resources"), json=body, headers=_headers(staff_token)).status_code == 201
        same_url = {**body, "name": "Another name"}
        same_name = {**body, "source_url": "http://93.184.216.34/b"}
        assert httpx.post(rag(base_url, course_id, "/resources"), json=same_url, headers=_headers(staff_token)).status_code == 409
        assert httpx.post(rag(base_url, course_id, "/resources"), json=same_name, headers=_headers(staff_token)).status_code == 409

    @pytest.mark.parametrize(
        "body",
        [
            {"resource_type": "syllabus", "name": "no url"},
            {"resource_type": "historical_qa", "name": "q", "source_url": "https://example.edu"},
            {"resource_type": "wiki", "name": "bad type", "source_url": "https://example.edu"},
            {"resource_type": "syllabus", "name": "", "source_url": "https://example.edu"},
            {"resource_type": "syllabus", "name": "extra", "source_url": "https://example.edu", "unexpected": 1},
        ],
    )
    def test_invalid_bodies_are_422(self, base_url, course_id, staff_token, body):
        r = httpx.post(rag(base_url, course_id, "/resources"), json=body, headers=_headers(staff_token))
        assert r.status_code == 422, r.text

    def test_the_board_history_resource_can_exist_only_once_per_course(self, base_url, course_id, staff_token):
        first = httpx.post(rag(base_url, course_id, "/resources"), json={"resource_type": "historical_qa", "name": "Board history"}, headers=_headers(staff_token))
        assert first.status_code == 201 and first.json()["source_kind"] == "board"
        second = httpx.post(rag(base_url, course_id, "/resources"), json={"resource_type": "historical_qa", "name": "Again"}, headers=_headers(staff_token))
        assert second.status_code == 409


# --------------------------------------------------------------------------
# Uploads (the fallback path)
# --------------------------------------------------------------------------


class TestUploads:
    def test_an_uploaded_page_is_stored_with_a_snapshot_and_keeps_its_source_override(self, base_url, course_id, staff_token):
        r = upload(base_url, course_id, staff_token, source_url="eval/sample_data/web/syllabus.html")
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["source_kind"] == "upload"
        assert body["source_url"] == "eval/sample_data/web/syllabus.html"
        assert body["snapshot_revision"] and len(body["snapshot_revision"]) == 64
        assert body["last_fetched_at"] is not None

    def test_a_repository_zip_is_accepted(self, base_url, course_id, staff_token):
        data = make_zip({"p1/instructions.md": b"# P1\n" + b"words " * 30, "p1/slides.pdf": b"%PDF-1.4 stub"})
        r = upload(base_url, course_id, staff_token, resource_type="repository", filename="repo.zip", content=data,
                   source_url="eval/sample_data/repo")  # fmt: skip
        assert r.status_code == 201, r.text

    @pytest.mark.parametrize(
        "resource_type, filename, content, fragment",
        [
            ("syllabus", "syllabus.pdf", SYLLABUS_HTML, ".html"),
            ("syllabus", "blank.html", b"<html><body><div id='root'></div></body></html>", "no readable text"),
            ("repository", "repo.tar.gz", b"x", ".zip"),
            ("repository", "repo.zip", b"this is not a zip", "not a valid zip"),
            ("repository", "empty.zip", make_zip({"main.py": b"print(1)"}), "no .md or .pdf"),
            ("historical_qa", "a.html", SYLLABUS_HTML, "Only syllabus"),
        ],
    )
    def test_unacceptable_uploads_are_refused_and_create_nothing(self, base_url, course_id, staff_token, resource_type, filename, content, fragment):
        r = upload(base_url, course_id, staff_token, resource_type=resource_type, filename=filename, content=content)
        assert r.status_code == 422, r.text
        assert fragment in r.json()["message"]
        listed = httpx.get(rag(base_url, course_id, "/resources"), headers=_headers(staff_token)).json()
        assert listed == []

    @pytest.mark.parametrize("name", ["../evil.md", "docs/../../evil.md", "/etc/evil.md"])
    def test_zip_slip_paths_are_refused(self, base_url, course_id, staff_token, name):
        r = upload(base_url, course_id, staff_token, resource_type="repository", filename="evil.zip",
                   content=make_zip({name: b"x"}))  # fmt: skip
        assert r.status_code == 422, r.text

    def test_an_oversized_upload_is_refused(self, base_url, course_id, staff_token):
        r = upload(base_url, course_id, staff_token, content=b"x" * (26 * 1024 * 1024))
        assert r.status_code == 413, r.text

    def test_a_duplicate_name_is_refused(self, base_url, course_id, staff_token):
        assert upload(base_url, course_id, staff_token, name="Syllabus").status_code == 201
        assert upload(base_url, course_id, staff_token, name="Syllabus").status_code == 409

    def test_a_student_cannot_upload(self, base_url, course_id, student_token):
        assert upload(base_url, course_id, student_token).status_code == 403

    def test_replacing_an_upload_changes_its_revision(self, base_url, course_id, staff_token):
        created = upload(base_url, course_id, staff_token, source_url="eval/sample_data/web/syllabus.html").json()
        r = httpx.put(
            rag(base_url, course_id, f"/resources/{created['id']}/upload"),
            files={"file": ("syllabus.html", SYLLABUS_HTML + b"<!-- edited -->", "text/html")},
            headers=_headers(staff_token),
            timeout=30.0,
        )
        assert r.status_code == 200, r.text
        assert r.json()["snapshot_revision"] != created["snapshot_revision"]
        assert r.json()["source_url"] == "eval/sample_data/web/syllabus.html"  # override kept

    def test_a_url_resource_cannot_be_replaced_by_upload(self, base_url, course_id, staff_token):
        created = httpx.post(
            rag(base_url, course_id, "/resources"),
            json={"resource_type": "syllabus", "name": "By URL", "source_url": "http://93.184.216.34/s"},
            headers=_headers(staff_token),
        ).json()
        r = httpx.put(
            rag(base_url, course_id, f"/resources/{created['id']}/upload"),
            files={"file": ("syllabus.html", SYLLABUS_HTML, "text/html")},
            headers=_headers(staff_token),
        )
        assert r.status_code == 422


# --------------------------------------------------------------------------
# Deleting, and isolation between courses
# --------------------------------------------------------------------------


def test_deleting_a_resource_removes_it(base_url, course_id, staff_token):
    created = upload(base_url, course_id, staff_token).json()
    r = httpx.delete(rag(base_url, course_id, f"/resources/{created['id']}"), headers=_headers(staff_token))
    assert r.status_code == 204
    assert httpx.get(rag(base_url, course_id, "/resources"), headers=_headers(staff_token)).json() == []
    again = httpx.delete(rag(base_url, course_id, f"/resources/{created['id']}"), headers=_headers(staff_token))
    assert again.status_code == 404


def test_a_resource_id_from_another_course_is_a_404(base_url, course_id, admin_token):
    """The admin may act in any course, so only the course/id match protects the resource."""
    other = httpx.post(f"{base_url}/api/admin/courses", json={"name": f"Other {uuid.uuid4().hex[:6]}", "semester": "Test"},
                       headers=_headers(admin_token)).json()["id"]  # fmt: skip
    created = upload(base_url, course_id, admin_token).json()
    assert httpx.get(rag(base_url, other, "/resources"), headers=_headers(admin_token)).json() == []
    for method, path, body in [
        ("DELETE", f"/resources/{created['id']}", None),
        ("POST", f"/resources/{created['id']}/ingest", {"profile": "baseline", "preset": "sliding-window"}),
    ]:
        r = httpx.request(method, rag(base_url, other, path), json=body, headers=_headers(admin_token))
        assert r.status_code == 404, (method, path, r.status_code)
    still_there = httpx.get(rag(base_url, course_id, "/resources"), headers=_headers(admin_token)).json()
    assert [x["id"] for x in still_there] == [created["id"]]


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------


def test_a_course_starts_with_no_profiles_and_deleting_an_unknown_one_is_404(base_url, course_id, staff_token):
    assert httpx.get(rag(base_url, course_id, "/profiles"), headers=_headers(staff_token)).json() == []
    r = httpx.delete(rag(base_url, course_id, "/profiles/nope"), headers=_headers(staff_token))
    assert r.status_code == 404
