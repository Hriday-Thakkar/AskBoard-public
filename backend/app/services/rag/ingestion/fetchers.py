"""
Getting source material onto disk: web pages, git repositories and uploads
(docs/design-rag.md section 8.1). Everything that reaches the network goes
through the SSRF guard in `safe_url.py`.
"""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import tempfile
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
import structlog

from .errors import IngestionError, UnsafeURLError
from .safe_url import parse_http_url, resolve_host, validate_repo_url
from .snapshots import MAX_SNAPSHOT_BYTES, directory_size

logger = structlog.get_logger()

MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
WEB_TIMEOUT_SECONDS = 15.0
CLONE_TIMEOUT_SECONDS = 120.0
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ZIP_MEMBERS = 2000
MAX_ZIP_UNCOMPRESSED_BYTES = 150 * 1024 * 1024
KEPT_SUFFIXES = (".md", ".pdf")

_HTML_TYPES = ("text/html", "application/xhtml+xml")
_REDIRECT_CODES = {301, 302, 303, 307, 308}

Resolver = Callable[..., Awaitable[list[str]]]


# --------------------------------------------------------------------------
# Web pages
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class FetchedPage:
    final_url: str  # after redirects, without a fragment
    content: bytes
    content_type: str


async def fetch_web(
    url: str,
    *,
    resolver: Resolver = resolve_host,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = WEB_TIMEOUT_SECONDS,
    max_bytes: int = MAX_PAGE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
) -> FetchedPage:
    """
    Fetch an HTML page. Redirects are followed by hand so every hop is checked;
    each hop is resolved once and the connection goes to that checked address
    (with the original Host header and TLS server name), so DNS rebinding
    cannot redirect the request to an internal address.
    """
    current = url
    async with httpx.AsyncClient(
        transport=transport, timeout=timeout, follow_redirects=False
    ) as client:
        for _ in range(max_redirects + 1):
            parts = parse_http_url(current)
            hostname = parts.hostname or ""
            port = parts.port or (443 if parts.scheme == "https" else 80)
            address = (await resolver(hostname, port))[0]
            host_literal = f"[{address}]" if ":" in address else address
            pinned = urlunsplit(
                (
                    parts.scheme,
                    f"{host_literal}:{port}",
                    parts.path or "/",
                    parts.query,
                    "",
                )
            )
            default_port = 443 if parts.scheme == "https" else 80
            host_header = hostname if port == default_port else f"{hostname}:{port}"

            try:
                async with client.stream(
                    "GET",
                    pinned,
                    headers={
                        "Host": host_header,
                        "User-Agent": "QnA-RAG-ingest/1.0",
                        "Accept": "text/html,application/xhtml+xml",
                    },
                    extensions={"sni_hostname": hostname},
                ) as response:
                    if response.status_code in _REDIRECT_CODES:
                        location = response.headers.get("location")
                        if not location:
                            raise IngestionError(
                                "The server sent a redirect with no location"
                            )
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        raise IngestionError(
                            f"The server answered HTTP {response.status_code} for {url}"
                        )
                    content_type = (
                        response.headers.get("content-type", "")
                        .split(";")[0]
                        .strip()
                        .lower()
                    )
                    if content_type and content_type not in _HTML_TYPES:
                        raise IngestionError(
                            f"Expected an HTML page but got {content_type}"
                        )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise IngestionError(
                                f"The page is larger than {max_bytes // (1024 * 1024)} MB"
                            )
            except httpx.HTTPError as exc:
                raise IngestionError(
                    f"Could not fetch {url}: {type(exc).__name__}"
                ) from exc

            final = urlsplit(current)
            return FetchedPage(
                final_url=urlunsplit(final._replace(fragment="")),
                content=bytes(body),
                content_type=content_type or "text/html",
            )
    raise IngestionError("The URL redirected too many times")


# --------------------------------------------------------------------------
# Git repositories
# --------------------------------------------------------------------------


def scrub(text: str, secret: str | None) -> str:
    """Remove a secret (and its base64 form) from text that may be logged or shown."""
    if not secret:
        return text
    encoded = base64.b64encode(f"oauth2:{secret}".encode()).decode()
    return text.replace(encoded, "***").replace(secret, "***")


def build_git_env(token: str | None, home: Path) -> dict[str, str]:
    """
    Environment for git. The token travels only here, as an HTTP auth header
    set through git's GIT_CONFIG_* variables: never in argv (visible in
    process listings) and never in the URL (stored in .git/config).
    """
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    if token:
        basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
        env.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
            }
        )
    return env


def build_clone_command(url: str, dest: Path) -> list[str]:
    return [
        "git",
        "-c", "protocol.allow=never",
        "-c", "protocol.https.allow=always",
        "-c", "http.followRedirects=false",
        "clone",
        "--depth", "1",
        "--single-branch",
        "--no-recurse-submodules",
        "--quiet",
        "--",
        url,
        str(dest),
    ]  # fmt: skip


GitRunner = Callable[
    [list[str], dict[str, str], float, Path | None], Awaitable[tuple[int, str, str]]
]


async def run_git(
    args: list[str], env: dict[str, str], timeout: float, cwd: Path | None = None
) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        cwd=cwd,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        raise IngestionError(
            f"git did not finish within {int(timeout)} seconds"
        ) from None
    return (
        process.returncode or 0,
        stdout.decode(errors="replace"),
        stderr.decode(errors="replace"),
    )


async def clone_repo(
    url: str,
    dest: Path,
    *,
    allowed_hosts: list[str],
    token: str | None,
    token_host: str,
    timeout: float = CLONE_TIMEOUT_SECONDS,
    resolver: Resolver = resolve_host,
    runner: GitRunner = run_git,
) -> str:
    """
    Shallow-clone `url` into `dest` and return the commit sha. The URL must be
    https on an allow-listed host; the token is attached only when the host is
    `token_host`.
    """
    parts = validate_repo_url(url, allowed_hosts)
    hostname = (parts.hostname or "").lower()
    await resolver(hostname, parts.port or 443, allow_private=True)

    use_token = token if token and hostname == token_host.lower() else None
    with tempfile.TemporaryDirectory(prefix="qna-git-home-") as home:
        env = build_git_env(use_token, Path(home))
        code, _, stderr = await runner(
            build_clone_command(url, dest), env, timeout, None
        )
        if code != 0:
            message = scrub(
                stderr.strip().splitlines()[-1] if stderr.strip() else "", use_token
            )
            raise IngestionError(f"git clone failed: {message or 'unknown error'}")
        if directory_size(dest) > MAX_SNAPSHOT_BYTES:
            shutil.rmtree(dest, ignore_errors=True)
            raise IngestionError(
                f"The repository is larger than {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MB"
            )
        code, stdout, stderr = await runner(
            ["git", "rev-parse", "HEAD"], env, 30.0, dest
        )
    if code != 0 or not stdout.strip():
        raise IngestionError("Could not read the cloned repository's commit")
    return stdout.strip()


def collect_repo_files(
    source: Path, dest: Path, *, max_file_bytes: int = MAX_FILE_BYTES
) -> list[str]:
    """
    Copy only the .md and .pdf files of a working tree into `dest`, keeping
    their relative paths. Skips .git, symlinks, oversized files and Git LFS
    pointer stubs. Returns the relative paths copied.
    """
    copied: list[str] = []
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if ".git" in relative.parts or path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in KEPT_SUFFIXES:
            continue
        if path.stat().st_size > max_file_bytes:
            logger.warning(
                "rag_repo_file_too_large", extra={"path": relative.as_posix()}
            )
            continue
        with path.open("rb") as handle:
            if handle.read(40).startswith(b"version https://git-lfs"):
                logger.warning(
                    "rag_repo_lfs_pointer_skipped", extra={"path": relative.as_posix()}
                )
                continue
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(relative.as_posix())
    return copied


# --------------------------------------------------------------------------
# Uploads
# --------------------------------------------------------------------------


def _safe_member_path(name: str) -> PurePosixPath:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":"):
        raise UnsafeURLError(f"The zip contains an absolute path: {name}")
    if ".." in path.parts:
        raise UnsafeURLError(f"The zip contains an unsafe path: {name}")
    return path


def unpack_zip(
    data: bytes,
    dest: Path,
    *,
    max_members: int = MAX_ZIP_MEMBERS,
    max_total_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
    max_file_bytes: int = MAX_FILE_BYTES,
) -> list[str]:
    """
    Extract the .md and .pdf members of an uploaded zip into `dest`. Rejects
    absolute and parent-directory paths (zip-slip), too many members, and
    archives that expand beyond the limit (counted while reading, since the
    sizes in a zip header can lie). If every kept file shares one top-level
    directory, that directory is stripped. Returns the relative paths written.
    """
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise IngestionError("The upload is not a valid zip file") from exc

    with archive:
        infos = archive.infolist()
        if len(infos) > max_members:
            raise IngestionError(f"The zip has more than {max_members} entries")

        kept: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
        for info in infos:
            if info.is_dir():
                continue
            path = _safe_member_path(info.filename)
            if path.parts and path.parts[0] == "__MACOSX":
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:  # symlink
                continue
            if path.suffix.lower() in KEPT_SUFFIXES:
                kept.append((info, path))
        if not kept:
            raise IngestionError("The zip contains no .md or .pdf files")

        first_parts = {path.parts[0] for _, path in kept}
        strip = len(first_parts) == 1 and all(len(path.parts) > 1 for _, path in kept)

        dest_root = dest.resolve()
        written: list[str] = []
        total = 0
        for info, path in kept:
            relative = PurePosixPath(*path.parts[1:]) if strip else path
            target = (dest / relative.as_posix()).resolve()
            if not target.is_relative_to(dest_root):
                raise UnsafeURLError(
                    f"The zip contains an unsafe path: {info.filename}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with archive.open(info) as source, target.open("wb") as out:
                while block := source.read(65536):
                    size += len(block)
                    total += len(block)
                    if size > max_file_bytes:
                        raise IngestionError(
                            f"{info.filename} is larger than the per-file limit"
                        )
                    if total > max_total_bytes:
                        raise IngestionError(
                            "The zip expands to more than the size limit"
                        )
                    out.write(block)
            written.append(relative.as_posix())
    return sorted(written)
