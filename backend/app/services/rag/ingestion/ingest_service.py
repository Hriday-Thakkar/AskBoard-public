"""
Ingestion orchestration (docs/design-rag.md sections 4, 7.3 and 8).

    register / upload  ->  snapshot on disk  ->  chunk by type  ->  embed
        ->  write a new generation to the profile's collection
        ->  delete the previous generation

Every step after the snapshot reads from disk, so profiles built at different
times are built from the same bytes. A run never leaves a collection empty: new
chunks are written with a new generation before the old ones are removed, and a
failed run deletes only its own partial chunks.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import structlog
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ....common.exceptions import (
    ConflictError,
    ServiceUnavailableError,
    UnprocessableError,
)
from ....config import settings
from ....database import AsyncSessionLocal
from ....models.rag import RagIngestion, RagIngestionProfile, RagResource
from ....models.user import User
from ....schemas.rag_ingestion import ResourceCreate
from ..types import Chunk
from .board import load_board_threads
from .chunkers.common import ChunkContext, EmbedFn
from .chunkers.html import chunk_html, html_to_sections
from .chunkers.markdown import chunk_markdown
from .chunkers.pdf import chunk_pdf, extract_pdf_passage
from .chunkers.qa import chunk_threads
from .chunkers.semantic import embed_all
from .errors import IngestionError, UnsafeURLError
from .fetchers import (
    clone_repo,
    collect_repo_files,
    fetch_web,
    unpack_zip,
)
from .ports import Backends
from .safe_url import parse_http_url, resolve_host, validate_repo_url
from .snapshots import (
    current_dir,
    delete_snapshot,
    read_snapshot_dir,
    resource_lock,
    write_snapshot,
)

logger = structlog.get_logger()

META_FILE = "_meta.json"
THREADS_FILE = "threads.json"
BOARD_RESOURCE_NAME = "Board history"
URL_RESOURCE_TYPES = ("syllabus", "schedule", "repository")
ACTIVE_STATUSES = ("PENDING", "RUNNING")
MAX_NOTE_CHARS = 1000


def data_root() -> Path:
    return Path(settings.RAG_DATA_DIR)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------


async def validate_source_url(
    resource_type: str, url: str, *, resolver=resolve_host
) -> str:
    """Check a URL a staff member wants fetched; returns the cleaned URL."""
    url = url.strip()
    try:
        if resource_type == "repository":
            parts = validate_repo_url(url, settings.rag_git_hosts_list)
            await resolver(parts.hostname or "", parts.port or 443, allow_private=True)
        else:
            parts = parse_http_url(url)
            await resolver(
                parts.hostname or "",
                parts.port or (443 if parts.scheme == "https" else 80),
            )
    except UnsafeURLError as exc:
        raise UnprocessableError(str(exc)) from exc
    return url


async def create_url_resource(
    db: AsyncSession,
    course_id: int,
    user: User,
    data: ResourceCreate,
    *,
    resolver=resolve_host,
) -> RagResource:
    if data.resource_type == "historical_qa":
        if data.source_url:
            raise UnprocessableError(
                "Historical Q&A reads the board itself and takes no URL"
            )
        return await ensure_board_resource(
            db, course_id, user, name=data.name, must_be_new=True
        )

    if not data.source_url:
        raise UnprocessableError(f"A {data.resource_type} resource needs a source_url")
    url = await validate_source_url(
        data.resource_type, data.source_url, resolver=resolver
    )

    existing_url = await db.execute(
        select(RagResource.id).where(
            RagResource.course_id == course_id,
            RagResource.resource_type == data.resource_type,
            RagResource.source_url == url,
        )
    )
    if existing_url.scalar_one_or_none() is not None:
        raise ConflictError("This URL is already registered for this resource type")

    return await _insert_resource(
        db,
        course_id=course_id,
        user=user,
        resource_type=data.resource_type,
        source_kind="url",
        name=data.name,
        source_url=url,
    )


async def _insert_resource(db: AsyncSession, *, user: User, **fields) -> RagResource:
    resource = RagResource(created_by_user_id=user.id, **fields)
    db.add(resource)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise ConflictError(
            f"A {fields['resource_type']} resource named {fields['name']!r} already exists"
        ) from exc
    # created_at is filled in by the database; load it now, because async
    # sessions cannot lazy-load it later when the response is built.
    await db.refresh(resource)
    return resource


async def ensure_board_resource(
    db: AsyncSession,
    course_id: int,
    user: User,
    *,
    name: str = BOARD_RESOURCE_NAME,
    must_be_new: bool = False,
) -> RagResource:
    """The course's historical-Q&A resource, created on first use."""
    result = await db.execute(
        select(RagResource).where(
            RagResource.course_id == course_id,
            RagResource.resource_type == "historical_qa",
        )
    )
    existing = result.scalars().first()
    if existing is not None:
        if must_be_new:
            raise ConflictError("This course already has a historical Q&A resource")
        return existing
    return await _insert_resource(
        db,
        course_id=course_id,
        user=user,
        resource_type="historical_qa",
        source_kind="board",
        name=name,
        source_url=None,
    )


# --------------------------------------------------------------------------
# Uploads (the fallback when a source cannot be fetched by URL)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class UploadedSource:
    filename: str
    content: bytes


def _safe_name(filename: str) -> str:
    name = PurePosixPath(filename.replace("\\", "/")).name
    if not name or name.startswith("."):
        raise UnprocessableError("The upload needs a usable file name")
    return name


def _populate_from_upload(
    resource_type: str, upload: UploadedSource, source_url: str | None
):
    """Return a `populate(tmp_dir)` callable that lays the upload out as a snapshot."""
    name = _safe_name(upload.filename)
    suffix = Path(name).suffix.lower()

    if resource_type in ("syllabus", "schedule"):
        if suffix not in (".html", ".htm"):
            raise UnprocessableError("Upload the page as an .html file")
        try:
            html_to_sections(
                upload.content
            )  # readable text? (raises IngestionError if not)
        except IngestionError as exc:
            raise UnprocessableError(str(exc)) from exc

        def populate(directory: Path) -> None:
            (directory / "page.html").write_bytes(upload.content)

    elif resource_type == "repository":
        if suffix not in (".zip", ".md", ".pdf"):
            raise UnprocessableError(
                "Upload a .zip of the repository files, or a single .md or .pdf"
            )

        def populate(directory: Path) -> None:
            if suffix == ".zip":
                unpack_zip(upload.content, directory)
            else:
                (directory / name).write_bytes(upload.content)

    else:
        raise UnprocessableError(
            "Only syllabus, schedule and repository resources can be uploaded"
        )

    def populate_with_meta(directory: Path) -> None:
        try:
            populate(directory)
        except IngestionError as exc:
            raise UnprocessableError(str(exc)) from exc
        (directory / META_FILE).write_text(
            json.dumps(
                {"kind": "upload", "original_name": name, "source_url": source_url}
            )
        )

    return populate_with_meta


async def _store_upload_snapshot(
    resource: RagResource, upload: UploadedSource, source_url: str | None
) -> None:
    populate = _populate_from_upload(resource.resource_type, upload, source_url)
    async with resource_lock(resource.id):
        revision = await asyncio.to_thread(
            write_snapshot, data_root(), resource.id, populate
        )
    resource.snapshot_revision = revision
    resource.last_fetched_at = _now()


async def create_upload_resource(
    db: AsyncSession,
    course_id: int,
    user: User,
    *,
    resource_type: str,
    name: str,
    upload: UploadedSource,
    source_url: str | None,
) -> RagResource:
    if resource_type not in URL_RESOURCE_TYPES:
        raise UnprocessableError(
            "Only syllabus, schedule and repository resources can be uploaded"
        )
    source_url = (source_url or "").strip() or None
    # Check the upload is acceptable before creating anything.
    _populate_from_upload(resource_type, upload, source_url)

    resource = await _insert_resource(
        db,
        course_id=course_id,
        user=user,
        resource_type=resource_type,
        source_kind="upload",
        name=name,
        source_url=source_url,
    )
    try:
        await _store_upload_snapshot(resource, upload, source_url)
    except Exception:
        delete_snapshot(data_root(), resource.id)
        raise
    return resource


async def replace_upload(
    db: AsyncSession,
    resource: RagResource,
    upload: UploadedSource,
    source_url: str | None,
) -> RagResource:
    if resource.source_kind != "upload":
        raise UnprocessableError(
            "Only uploaded resources are replaced by a new upload; re-sync URL resources instead"
        )
    await _ensure_not_running(db, resource.id)
    source_url = (source_url or "").strip() or resource.source_url
    resource.source_url = source_url
    await _store_upload_snapshot(resource, upload, source_url)
    return resource


# --------------------------------------------------------------------------
# Claiming a run
# --------------------------------------------------------------------------


async def _ensure_not_running(db: AsyncSession, resource_id: int) -> None:
    running = await db.execute(
        select(RagIngestion.id).where(
            RagIngestion.resource_id == resource_id,
            RagIngestion.status.in_(ACTIVE_STATUSES),
        )
    )
    if running.first() is not None:
        raise ConflictError(
            "An ingestion of this resource is still running; wait for it to finish"
        )


async def claim_ingestion(
    db: AsyncSession, resource: RagResource, profile: RagIngestionProfile
) -> tuple[RagIngestion, bool]:
    """
    Mark (resource, profile) as PENDING. Returns (row, claimed). `claimed` is
    False if a run was already pending or running, so the caller can skip it
    (ingest-all) or report a conflict (a single ingest).
    """
    result = await db.execute(
        select(RagIngestion).where(
            RagIngestion.resource_id == resource.id,
            RagIngestion.profile_id == profile.id,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        row = RagIngestion(
            resource_id=resource.id, profile_id=profile.id, status="PENDING"
        )
        db.add(row)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            return row, False
        await db.refresh(row)
        return row, True

    claimed = await db.execute(
        update(RagIngestion)
        .where(RagIngestion.id == row.id, RagIngestion.status.notin_(ACTIVE_STATUSES))
        .values(status="PENDING", error=None, finished_at=None)
    )
    await db.refresh(row)
    return row, claimed.rowcount == 1


# --------------------------------------------------------------------------
# Fetching a snapshot
# --------------------------------------------------------------------------


def _repo_web_url(clone_url: str) -> str:
    parts = urlsplit(clone_url.strip())
    path = parts.path.rstrip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    return f"{parts.scheme}://{parts.netloc}{path}"


async def refresh_snapshot(db: AsyncSession, resource: RagResource) -> None:
    """Re-fetch the source into a new snapshot and record its revision."""
    root = data_root()

    if resource.source_kind == "upload":
        raise IngestionError(
            "An uploaded resource cannot be re-fetched; upload the new file instead"
        )

    if resource.source_kind == "board":
        threads = await load_board_threads(db, resource.course_id)

        def populate_board(directory: Path) -> None:
            (directory / THREADS_FILE).write_text(json.dumps(threads))
            (directory / META_FILE).write_text(json.dumps({"kind": "board"}))

        revision = await asyncio.to_thread(
            write_snapshot, root, resource.id, populate_board
        )

    elif resource.resource_type in ("syllabus", "schedule"):
        page = await fetch_web(resource.source_url or "")

        def populate_page(directory: Path) -> None:
            (directory / "page.html").write_bytes(page.content)
            (directory / META_FILE).write_text(
                json.dumps({"kind": "url", "final_url": page.final_url})
            )

        revision = await asyncio.to_thread(
            write_snapshot, root, resource.id, populate_page
        )

    else:  # repository
        with tempfile.TemporaryDirectory(prefix="qna-clone-") as scratch:
            clone_dir = Path(scratch) / "repo"
            sha = await clone_repo(
                resource.source_url or "",
                clone_dir,
                allowed_hosts=settings.rag_git_hosts_list,
                token=settings.GITLAB_ACCESS_TOKEN or None,
                token_host=settings.GITLAB_HOST,
            )

            def populate_repo(directory: Path) -> None:
                collect_repo_files(clone_dir, directory)
                (directory / META_FILE).write_text(
                    json.dumps(
                        {
                            "kind": "url",
                            "commit_sha": sha,
                            "repo_web_url": _repo_web_url(resource.source_url or ""),
                        }
                    )
                )

            revision = await asyncio.to_thread(
                write_snapshot, root, resource.id, populate_repo
            )

    resource.snapshot_revision = revision
    resource.last_fetched_at = _now()


# --------------------------------------------------------------------------
# Chunking a snapshot
# --------------------------------------------------------------------------


def _read_meta(snapshot: Path) -> dict:
    meta_path = snapshot / META_FILE
    return json.loads(meta_path.read_text()) if meta_path.exists() else {}


def _snapshot_files(snapshot: Path) -> list[Path]:
    return sorted(p for p in snapshot.rglob("*") if p.is_file() and p.name != META_FILE)


async def build_chunks(
    resource: RagResource,
    profile: RagIngestionProfile,
    snapshot: Path,
    generation: int,
    embed: EmbedFn,
) -> tuple[list[Chunk], list[str]]:
    """Chunk every file of a snapshot. Returns (chunks, notes about skipped files)."""
    meta = await asyncio.to_thread(_read_meta, snapshot)
    base = dict(
        course_id=resource.course_id,
        resource_id=resource.id,
        profile=profile.name,
        generation=generation,
    )
    chunking = profile.chunking
    notes: list[str] = []

    if resource.resource_type == "historical_qa":
        threads = json.loads(
            await asyncio.to_thread((snapshot / THREADS_FILE).read_text)
        )
        ctx = ChunkContext(source_url="", **base)
        return chunk_threads(threads, ctx), notes

    if resource.resource_type in ("syllabus", "schedule"):
        html = await asyncio.to_thread((snapshot / "page.html").read_bytes)
        if meta.get("kind") == "upload":
            url = (
                resource.source_url or meta.get("original_name") or "uploaded-page.html"
            )
        else:
            url = meta.get("final_url") or resource.source_url or ""
        ctx = ChunkContext(source_url=url, **base)
        chunks = await chunk_html(
            html, ctx, resource.resource_type, chunking[resource.resource_type], embed
        )
        return chunks, notes

    # repository: markdown and pdf files
    chunks: list[Chunk] = []
    upload_base = (
        resource.source_url or Path(meta.get("original_name") or "upload").stem
    ).rstrip("/")
    for path in await asyncio.to_thread(_snapshot_files, snapshot):
        relative = path.relative_to(snapshot).as_posix()
        if meta.get("kind") == "upload":
            file_url = f"{upload_base}/{relative}"
            commit_sha = ""
        else:
            file_url = f"{meta['repo_web_url']}/-/blob/{meta['commit_sha']}/{relative}"
            commit_sha = meta["commit_sha"]
        ctx = ChunkContext(
            source_url=file_url, source_path=relative, commit_sha=commit_sha, **base
        )
        try:
            if path.suffix.lower() == ".md":
                text = await asyncio.to_thread(path.read_text, "utf-8", "replace")
                file_chunks = await chunk_markdown(
                    text, ctx, chunking["repo_markdown"], embed
                )
            else:
                data = await asyncio.to_thread(path.read_bytes)
                passage = await asyncio.to_thread(extract_pdf_passage, data)
                file_chunks = await chunk_pdf(passage, ctx, chunking["repo_pdf"], embed)
        except IngestionError as exc:
            notes.append(f"{relative}: {exc}")
            continue
        chunks.extend(file_chunks)
    return chunks, notes


# --------------------------------------------------------------------------
# Running an ingestion
# --------------------------------------------------------------------------


def _clip(text: str, limit: int = MAX_NOTE_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def run_ingestion(
    resource_id: int,
    profile_id: int,
    *,
    refetch: bool,
    backends: Backends,
    session_factory=AsyncSessionLocal,
) -> None:
    """
    Run one (resource, profile) ingestion to completion. Never raises: the
    outcome is recorded on the `rag_ingestions` row (DONE, or FAILED with a
    message that is safe to show staff).
    """
    async with session_factory() as db:
        ingestion = (
            await db.execute(
                select(RagIngestion).where(
                    RagIngestion.resource_id == resource_id,
                    RagIngestion.profile_id == profile_id,
                )
            )
        ).scalar_one()
        resource = await db.get(RagResource, resource_id)
        profile = await db.get(RagIngestionProfile, profile_id)
        ingestion.status = "RUNNING"
        ingestion.started_at = _now()
        ingestion.error = None
        ingestion.generation += 1
        generation = ingestion.generation
        course_id, profile_name, model = (
            resource.course_id,
            profile.name,
            profile.embedding_model,
        )
        await db.commit()

    async def embed(texts: list[str]) -> list[list[float]]:
        return await backends.embedder.embed_documents(model, texts)

    outcome: dict = {}
    try:
        async with resource_lock(resource_id):
            async with session_factory() as db:
                resource = await db.get(RagResource, resource_id)
                profile = await db.get(RagIngestionProfile, profile_id)
                snapshot = read_snapshot_dir(data_root(), resource_id)
                if refetch or snapshot is None:
                    await refresh_snapshot(db, resource)
                    await db.commit()
                    snapshot = current_dir(data_root(), resource_id)
                revision = resource.snapshot_revision

                chunks, notes = await build_chunks(
                    resource, profile, snapshot, generation, embed
                )
            if not chunks:
                raise IngestionError("The source produced no text to index")

            embeddings = await embed_all(embed, [c.text for c in chunks])
            await backends.store.upsert_chunks(
                course_id, profile_name, chunks, embeddings
            )
            await backends.store.delete_resource(
                course_id, profile_name, resource_id, generation_ne=generation
            )
        outcome = {
            "status": "DONE",
            "chunk_count": len(chunks),
            "source_revision": revision,
            "error": _clip("Skipped files: " + "; ".join(notes)) if notes else None,
        }
    except IngestionError as exc:
        outcome = {"status": "FAILED", "error": _clip(str(exc))}
    except ServiceUnavailableError as exc:
        outcome = {"status": "FAILED", "error": _clip(exc.message)}
    except Exception:
        logger.exception(
            "rag_ingestion_crashed", resource_id=resource_id, profile=profile_name
        )
        outcome = {
            "status": "FAILED",
            "error": "Unexpected error while ingesting; see the server log",
        }

    if outcome["status"] == "FAILED":
        try:  # leave the previous generation untouched, drop this run's partial chunks
            await backends.store.delete_resource(
                course_id, profile_name, resource_id, generation_eq=generation
            )
        except Exception:
            logger.warning("rag_ingestion_cleanup_failed", resource_id=resource_id)

    async with session_factory() as db:
        ingestion = (
            await db.execute(
                select(RagIngestion).where(
                    RagIngestion.resource_id == resource_id,
                    RagIngestion.profile_id == profile_id,
                )
            )
        ).scalar_one()
        ingestion.status = outcome["status"]
        ingestion.error = outcome.get("error")
        ingestion.finished_at = _now()
        if outcome["status"] == "DONE":
            ingestion.chunk_count = outcome["chunk_count"]
            ingestion.source_revision = outcome["source_revision"]
        await db.commit()
    logger.info(
        "rag_ingestion_finished",
        resource_id=resource_id,
        profile=profile_name,
        status=outcome["status"],
        chunks=outcome.get("chunk_count"),
    )


async def run_ingestions(
    jobs: list[tuple[int, int]],
    *,
    refetch: bool,
    backends: Backends,
    session_factory=AsyncSessionLocal,
) -> None:
    """Run several (resource_id, profile_id) jobs one after another."""
    for resource_id, profile_id in jobs:
        await run_ingestion(
            resource_id,
            profile_id,
            refetch=refetch,
            backends=backends,
            session_factory=session_factory,
        )


async def recover_stuck_ingestions(session_factory=AsyncSessionLocal) -> int:
    """After a restart no ingestion is actually running: fail the ones recorded as such."""
    async with session_factory() as db:
        result = await db.execute(
            update(RagIngestion)
            .where(RagIngestion.status.in_(ACTIVE_STATUSES))
            .values(
                status="FAILED",
                error="Interrupted by a server restart; ingest again",
                finished_at=_now(),
            )
        )
        await db.commit()
        return result.rowcount or 0


# --------------------------------------------------------------------------
# Listing and deleting
# --------------------------------------------------------------------------


async def list_resources(
    db: AsyncSession, course_id: int, backends: Backends | None
) -> list[dict]:
    """Resources with per-profile ingestion state, ready for `ResourceOut`."""
    resources = (
        (
            await db.execute(
                select(RagResource)
                .options(
                    selectinload(RagResource.ingestions).selectinload(
                        RagIngestion.profile
                    )
                )
                .where(RagResource.course_id == course_id)
                .order_by(RagResource.id)
            )
        )
        .scalars()
        .all()
    )
    out = []
    for resource in resources:
        ingestions = []
        for ing in sorted(resource.ingestions, key=lambda i: i.profile.name):
            ingestions.append(await ingestion_view(resource, ing, backends))
        out.append({**_resource_fields(resource), "ingestions": ingestions})
    return out


def _resource_fields(resource: RagResource) -> dict:
    return {
        "id": resource.id,
        "course_id": resource.course_id,
        "resource_type": resource.resource_type,
        "source_kind": resource.source_kind,
        "name": resource.name,
        "source_url": resource.source_url,
        "snapshot_revision": resource.snapshot_revision,
        "last_fetched_at": resource.last_fetched_at,
        "created_at": resource.created_at,
    }


def resource_view(resource: RagResource, ingestions: list[dict] | None = None) -> dict:
    return {**_resource_fields(resource), "ingestions": ingestions or []}


async def ingestion_view(
    resource: RagResource, ing: RagIngestion, backends: Backends | None
) -> dict:
    indexed: int | None = None
    if backends is not None and ing.status == "DONE":
        try:
            indexed = await backends.store.count(
                resource.course_id, ing.profile.name, resource.id
            )
        except Exception:
            indexed = None
    done = ing.status == "DONE"
    return {
        "resource_id": resource.id,
        "profile": ing.profile.name,
        "status": ing.status,
        "generation": ing.generation,
        "chunk_count": ing.chunk_count,
        "indexed_chunks": indexed,
        "stale": done and ing.source_revision != resource.snapshot_revision,
        "needs_reingest": done and indexed is not None and indexed != ing.chunk_count,
        "error": ing.error,
        "started_at": ing.started_at,
        "finished_at": ing.finished_at,
    }


async def delete_resource(
    db: AsyncSession, resource: RagResource, backends: Backends | None
) -> None:
    """Remove a resource: its chunks in every profile, its rows and its snapshot."""
    await _ensure_not_running(db, resource.id)
    ingestions = (
        (
            await db.execute(
                select(RagIngestion)
                .options(selectinload(RagIngestion.profile))
                .where(RagIngestion.resource_id == resource.id)
            )
        )
        .scalars()
        .all()
    )
    if ingestions:
        if backends is None:
            raise ServiceUnavailableError(
                "The vector store is unavailable; try again later"
            )
        for ing in ingestions:
            try:
                await backends.store.delete_resource(
                    resource.course_id, ing.profile.name, resource.id
                )
            except Exception as exc:
                raise ServiceUnavailableError(
                    "The vector store could not be reached"
                ) from exc
    await db.delete(resource)
    await db.flush()
    await asyncio.to_thread(delete_snapshot, data_root(), resource.id)
