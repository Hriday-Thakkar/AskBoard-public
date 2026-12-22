"""
Unit tests for fetching sources: web pages, git clones and uploaded zips. No
network or git server is used; HTTP is mocked and git is replaced by a fake
runner so the tests can check exactly what would be executed.
"""
from __future__ import annotations

import sys
import zipfile
from io import BytesIO
from pathlib import Path

import httpx
import pytest

from app.services.rag.ingestion.errors import IngestionError, UnsafeURLError
from app.services.rag.ingestion.fetchers import (
    build_clone_command,
    build_git_env,
    clone_repo,
    collect_repo_files,
    fetch_web,
    run_git,
    scrub,
    unpack_zip,
)

PUBLIC_IP = "93.184.216.34"


async def public_resolver(host, port, allow_private=False):
    return [PUBLIC_IP]


def html_response(body=b"<html><body><p>hello</p></body></html>", content_type="text/html; charset=utf-8"):
    return httpx.Response(200, content=body, headers={"content-type": content_type})


# --------------------------------------------------------------------------
# fetch_web
# --------------------------------------------------------------------------


async def test_fetch_web_connects_to_the_checked_ip_but_sends_the_original_host():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["host"] = request.headers["host"]
        return html_response()

    page = await fetch_web(
        "https://example.com/syllabus#section",
        resolver=public_resolver,
        transport=httpx.MockTransport(handler),
    )
    assert seen["url"].startswith(f"https://{PUBLIC_IP}/syllabus")
    assert seen["host"] == "example.com"
    assert page.final_url == "https://example.com/syllabus"  # fragment dropped
    assert page.content.startswith(b"<html>")


async def test_fetch_web_brackets_ipv6_addresses():
    async def v6(host, port, allow_private=False):
        return ["2606:4700:4700::1111"]

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return html_response()

    await fetch_web("http://example.com/", resolver=v6, transport=httpx.MockTransport(handler))
    assert "[2606:4700:4700::1111]" in seen["url"]


async def test_fetch_web_follows_redirects_and_returns_the_final_url():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return html_response()

    page = await fetch_web(
        "https://example.com/old", resolver=public_resolver, transport=httpx.MockTransport(handler)
    )
    assert page.final_url == "https://example.com/new"


async def test_a_redirect_to_an_internal_host_is_refused():
    async def resolver(host, port, allow_private=False):
        if host == "internal.example":
            raise UnsafeURLError("blocked")
        return [PUBLIC_IP]

    def handler(request):
        return httpx.Response(302, headers={"location": "http://internal.example/admin"})

    with pytest.raises(UnsafeURLError):
        await fetch_web(
            "https://example.com/", resolver=resolver, transport=httpx.MockTransport(handler)
        )


async def test_redirect_loops_are_cut_off():
    def handler(request):
        return httpx.Response(302, headers={"location": "/again"})

    with pytest.raises(IngestionError, match="too many times"):
        await fetch_web(
            "https://example.com/",
            resolver=public_resolver,
            transport=httpx.MockTransport(handler),
            max_redirects=3,
        )


async def test_non_html_content_is_rejected():
    def handler(request):
        return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})

    with pytest.raises(IngestionError, match="Expected an HTML page"):
        await fetch_web(
            "https://example.com/", resolver=public_resolver, transport=httpx.MockTransport(handler)
        )


async def test_oversized_pages_are_rejected():
    def handler(request):
        return html_response(body=b"x" * 5000)

    with pytest.raises(IngestionError, match="larger than"):
        await fetch_web(
            "https://example.com/",
            resolver=public_resolver,
            transport=httpx.MockTransport(handler),
            max_bytes=1024,
        )


async def test_http_errors_become_ingestion_errors():
    def handler(request):
        return httpx.Response(404)

    with pytest.raises(IngestionError, match="HTTP 404"):
        await fetch_web(
            "https://example.com/missing",
            resolver=public_resolver,
            transport=httpx.MockTransport(handler),
        )


async def test_non_http_schemes_never_reach_the_network():
    def handler(request):
        raise AssertionError("must not be called")

    with pytest.raises(UnsafeURLError):
        await fetch_web(
            "file:///etc/passwd", resolver=public_resolver, transport=httpx.MockTransport(handler)
        )


# --------------------------------------------------------------------------
# clone_repo
# --------------------------------------------------------------------------

TOKEN = "glpat-supersecret"
GITLAB = "git.doit.wisc.edu"


class FakeGit:
    """Records each call and pretends to be git."""

    def __init__(self, clone_code=0, clone_stderr="", sha="a" * 40):
        self.calls = []
        self.clone_code, self.clone_stderr, self.sha = clone_code, clone_stderr, sha

    async def __call__(self, args, env, timeout, cwd):
        self.calls.append({"args": args, "env": env, "timeout": timeout, "cwd": cwd})
        if "clone" in args:
            if self.clone_code == 0:
                Path(args[-1]).mkdir(parents=True, exist_ok=True)
                (Path(args[-1]) / "README.md").write_text("hi")
            return self.clone_code, "", self.clone_stderr
        return 0, self.sha + "\n", ""


async def trusted_resolver(host, port, allow_private=False):
    assert allow_private is True  # repo hosts are trusted by name
    return ["10.9.8.7"]


async def test_clone_returns_the_commit_and_keeps_the_token_out_of_argv(tmp_path):
    git = FakeGit()
    sha = await clone_repo(
        f"https://{GITLAB}/group/course.git",
        tmp_path / "clone",
        allowed_hosts=[GITLAB],
        token=TOKEN,
        token_host=GITLAB,
        resolver=trusted_resolver,
        runner=git,
    )
    assert sha == "a" * 40
    clone_call = git.calls[0]
    assert TOKEN not in " ".join(clone_call["args"])
    assert f"@{GITLAB}" not in " ".join(clone_call["args"])  # no credentials in the URL
    assert clone_call["env"]["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    assert clone_call["env"]["GIT_TERMINAL_PROMPT"] == "0"


async def test_the_token_is_not_sent_to_other_allowed_hosts(tmp_path):
    git = FakeGit()
    await clone_repo(
        "https://other.example.edu/group/course.git",
        tmp_path / "clone",
        allowed_hosts=[GITLAB, "other.example.edu"],
        token=TOKEN,
        token_host=GITLAB,
        resolver=trusted_resolver,
        runner=git,
    )
    assert "GIT_CONFIG_COUNT" not in git.calls[0]["env"]


async def test_hosts_off_the_allow_list_are_refused_before_git_runs(tmp_path):
    git = FakeGit()
    with pytest.raises(UnsafeURLError):
        await clone_repo(
            "https://evil.example.com/x.git",
            tmp_path / "clone",
            allowed_hosts=[GITLAB],
            token=TOKEN,
            token_host=GITLAB,
            resolver=trusted_resolver,
            runner=git,
        )
    assert git.calls == []


async def test_a_failed_clone_never_leaks_the_token(tmp_path):
    basic = __import__("base64").b64encode(f"oauth2:{TOKEN}".encode()).decode()
    git = FakeGit(clone_code=128, clone_stderr=f"fatal: auth failed for {TOKEN} / {basic}")
    with pytest.raises(IngestionError) as excinfo:
        await clone_repo(
            f"https://{GITLAB}/group/course.git",
            tmp_path / "clone",
            allowed_hosts=[GITLAB],
            token=TOKEN,
            token_host=GITLAB,
            resolver=trusted_resolver,
            runner=git,
        )
    assert TOKEN not in str(excinfo.value)
    assert basic not in str(excinfo.value)


def test_the_clone_command_is_shallow_and_locked_down(tmp_path):
    command = build_clone_command("https://git.doit.wisc.edu/g/p.git", tmp_path / "c")
    joined = " ".join(command)
    for expected in (
        "protocol.allow=never",
        "protocol.https.allow=always",
        "http.followRedirects=false",
        "--depth 1",
        "--single-branch",
        "--no-recurse-submodules",
    ):
        assert expected in joined
    assert command[command.index("--") + 1] == "https://git.doit.wisc.edu/g/p.git"


def test_git_env_without_a_token_has_no_auth_header(tmp_path):
    env = build_git_env(None, tmp_path)
    assert not any(key.startswith("GIT_CONFIG_KEY") for key in env)


def test_scrub_removes_the_secret():
    assert "secret" not in scrub("failed with secret here", "secret")
    assert scrub("nothing to hide", None) == "nothing to hide"


# --------------------------------------------------------------------------
# collect_repo_files
# --------------------------------------------------------------------------


def test_only_markdown_and_pdf_files_are_collected(tmp_path):
    source, dest = tmp_path / "src", tmp_path / "dest"
    (source / "docs").mkdir(parents=True)
    (source / ".git").mkdir()
    (source / "README.md").write_text("# hi")
    (source / "docs" / "guide.MD").write_text("# guide")
    (source / "slides.pdf").write_bytes(b"%PDF")
    (source / "main.py").write_text("print(1)")
    (source / ".git" / "notes.md").write_text("git internals")
    (source / "lfs.pdf").write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\n")
    (source / "big.md").write_bytes(b"x" * 200)
    (source / "link.md").symlink_to(source / "README.md")

    copied = collect_repo_files(source, dest, max_file_bytes=100)

    assert copied == ["README.md", "docs/guide.MD", "slides.pdf"]
    assert (dest / "docs" / "guide.MD").exists()
    assert not (dest / "main.py").exists()


# --------------------------------------------------------------------------
# unpack_zip
# --------------------------------------------------------------------------


def make_zip(files: dict[str, bytes], symlinks: tuple[str, ...] = ()) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        for name in symlinks:
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "target.md")
    return buffer.getvalue()


def test_zip_extracts_markdown_and_pdf_and_strips_a_single_top_level_folder(tmp_path):
    data = make_zip(
        {
            "course/README.md": b"# readme",
            "course/docs/a.md": b"# a",
            "course/slides.pdf": b"%PDF",
            "course/script.py": b"print(1)",
            "__MACOSX/course/._README.md": b"junk",
        }
    )
    written = unpack_zip(data, tmp_path)
    assert written == ["README.md", "docs/a.md", "slides.pdf"]
    assert (tmp_path / "docs" / "a.md").read_text() == "# a"


def test_zip_with_files_at_the_top_level_is_not_stripped(tmp_path):
    written = unpack_zip(make_zip({"a.md": b"x", "docs/b.md": b"y"}), tmp_path)
    assert written == ["a.md", "docs/b.md"]


@pytest.mark.parametrize("name", ["../evil.md", "docs/../../evil.md", "/etc/evil.md", "C:/evil.md", "a\\..\\..\\evil.md"])
def test_zip_slip_paths_are_rejected(tmp_path, name):
    with pytest.raises(UnsafeURLError):
        unpack_zip(make_zip({name: b"x"}), tmp_path / "out")
    assert not (tmp_path / "evil.md").exists()


def test_zip_symlinks_are_skipped(tmp_path):
    data = make_zip({"a.md": b"x"}, symlinks=("link.md",))
    assert unpack_zip(data, tmp_path) == ["a.md"]


def test_a_zip_with_too_many_entries_is_rejected(tmp_path):
    data = make_zip({f"f{i}.md": b"x" for i in range(5)})
    with pytest.raises(IngestionError, match="more than"):
        unpack_zip(data, tmp_path, max_members=3)


def test_a_zip_that_expands_too_far_is_rejected(tmp_path):
    data = make_zip({"a.md": b"x" * 600, "b.md": b"x" * 600})
    with pytest.raises(IngestionError, match="size limit"):
        unpack_zip(data, tmp_path, max_total_bytes=1000)


def test_a_zip_with_an_oversized_file_is_rejected(tmp_path):
    with pytest.raises(IngestionError, match="per-file"):
        unpack_zip(make_zip({"a.md": b"x" * 600}), tmp_path, max_file_bytes=500)


def test_a_zip_without_documents_is_rejected(tmp_path):
    with pytest.raises(IngestionError, match="no .md or .pdf"):
        unpack_zip(make_zip({"main.py": b"x"}), tmp_path)


def test_a_non_zip_upload_is_rejected(tmp_path):
    with pytest.raises(IngestionError, match="not a valid zip"):
        unpack_zip(b"this is not a zip", tmp_path)


# --------------------------------------------------------------------------
# run_git (the real subprocess wrapper, exercised with a harmless command)
# --------------------------------------------------------------------------


async def test_run_git_returns_exit_code_and_output():
    code, out, err = await run_git([sys.executable, "-c", "print('ok')"], {}, 10.0)
    assert (code, out.strip()) == (0, "ok")
    code, _, err = await run_git(
        [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"], {}, 10.0
    )
    assert code == 3 and "boom" in err


async def test_run_git_kills_a_command_that_runs_too_long():
    with pytest.raises(IngestionError, match="did not finish"):
        await run_git([sys.executable, "-c", "import time; time.sleep(30)"], {}, 0.5)
