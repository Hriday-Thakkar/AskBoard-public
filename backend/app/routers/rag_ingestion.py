"""
Staff routes for registering course material and ingesting it into profiles
(docs/design-rag.md sections 10 and 11). Every route is staff-only, and every
lookup matches both the id and the course in the path, so an id from another
course is a 404.
"""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..common.dependencies import CourseMember, require_course_staff
from ..common.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnprocessableError,
)
from ..common.uploads import read_upload_capped
from ..database import get_db
from ..models.rag import RagIngestion, RagIngestionProfile, RagResource
from ..schemas.rag_ingestion import (
    IngestAccepted,
    IngestionOut,
    IngestRequest,
    ProfileOut,
    ResourceCreate,
    ResourceOut,
)
from ..services.rag.ingestion import ingest_service as svc
from ..services.rag.ingestion.backends import get_backends, get_backends_optional
from ..services.rag.ingestion.fetchers import MAX_FILE_BYTES
from ..services.rag.ingestion.ports import Backends
from ..services.rag.ingestion.profiles import (
    collection_name,
    get_profile,
    resolve_profile,
)

router = APIRouter(prefix="/courses/{course_id}/rag", tags=["rag-ingestion"])
logger = structlog.get_logger()

Staff = Annotated[CourseMember, Depends(require_course_staff)]
Db = Annotated[AsyncSession, Depends(get_db)]


async def _get_resource(
    db: AsyncSession, course_id: int, resource_id: int
) -> RagResource:
    result = await db.execute(
        select(RagResource).where(
            RagResource.id == resource_id, RagResource.course_id == course_id
        )
    )
    resource = result.scalar_one_or_none()
    if resource is None:
        raise NotFoundError(f"Resource {resource_id} not found in course {course_id}")
    return resource


async def _with_ingestions(
    db: AsyncSession, resource: RagResource, backends: Backends | None
) -> dict:
    rows = (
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
    views = [await svc.ingestion_view(resource, row, backends) for row in rows]
    return svc.resource_view(resource, views)


# --------------------------------------------------------------------------
# Resources
# --------------------------------------------------------------------------


@router.get("/resources", response_model=list[ResourceOut])
async def list_resources(
    course_id: int,
    _: Staff,
    db: Db,
    backends: Annotated[Backends | None, Depends(get_backends_optional)],
) -> list[dict]:
    return await svc.list_resources(db, course_id, backends)


@router.post("/resources", response_model=ResourceOut, status_code=201)
async def register_resource(
    course_id: int, body: ResourceCreate, member: Staff, db: Db
) -> dict:
    resource = await svc.create_url_resource(db, course_id, member.user, body)
    return svc.resource_view(resource)


@router.post("/resources/upload", response_model=ResourceOut, status_code=201)
async def upload_resource(
    course_id: int,
    member: Staff,
    db: Db,
    resource_type: Annotated[str, Form()],
    name: Annotated[str, Form(min_length=1, max_length=255)],
    file: Annotated[
        UploadFile,
        File(description="HTML page, or a zip / .md / .pdf for a repository"),
    ],
    source_url: Annotated[str | None, Form(max_length=2048)] = None,
) -> dict:
    content = await read_upload_capped(file, MAX_FILE_BYTES)
    resource = await svc.create_upload_resource(
        db,
        course_id,
        member.user,
        resource_type=resource_type,
        name=name,
        upload=svc.UploadedSource(file.filename or "", content),
        source_url=source_url,
    )
    return svc.resource_view(resource)


@router.put("/resources/{resource_id}/upload", response_model=ResourceOut)
async def replace_resource_upload(
    course_id: int,
    resource_id: int,
    _: Staff,
    db: Db,
    file: Annotated[UploadFile, File()],
    source_url: Annotated[str | None, Form(max_length=2048)] = None,
) -> dict:
    resource = await _get_resource(db, course_id, resource_id)
    content = await read_upload_capped(file, MAX_FILE_BYTES)
    resource = await svc.replace_upload(
        db, resource, svc.UploadedSource(file.filename or "", content), source_url
    )
    return svc.resource_view(resource)


@router.delete("/resources/{resource_id}", status_code=204)
async def delete_resource(
    course_id: int,
    resource_id: int,
    _: Staff,
    db: Db,
    backends: Annotated[Backends | None, Depends(get_backends_optional)],
) -> None:
    resource = await _get_resource(db, course_id, resource_id)
    await svc.delete_resource(db, resource, backends)


# --------------------------------------------------------------------------
# Ingestion
# --------------------------------------------------------------------------


async def _queue_for_profile(
    db: AsyncSession,
    resources: list[RagResource],
    profile: RagIngestionProfile,
    refetch: bool,
) -> tuple[list[tuple[int, int]], list[dict]]:
    """Claim each (resource, profile); returns the jobs to run and a view of every row."""
    jobs: list[tuple[int, int]] = []
    views: list[dict] = []
    for resource in resources:
        row, claimed = await svc.claim_ingestion(db, resource, profile)
        row.profile = profile
        if claimed:
            jobs.append((resource.id, profile.id))
        views.append(await svc.ingestion_view(resource, row, None))
    return jobs, views


@router.post(
    "/resources/{resource_id}/ingest", response_model=IngestionOut, status_code=202
)
async def ingest_resource(
    course_id: int,
    resource_id: int,
    body: IngestRequest,
    member: Staff,
    db: Db,
    background: BackgroundTasks,
) -> dict:
    resource = await _get_resource(
        db, course_id, resource_id
    )  # 404 before anything else
    backends = (
        get_backends()
    )  # 503 if the embedding / vector-store services are missing
    if body.refetch and resource.source_kind == "upload":
        raise UnprocessableError(
            "An uploaded resource cannot be re-fetched; replace it with PUT /resources/{id}/upload"
        )

    profile, created = await resolve_profile(db, course_id, body, backends.embedder)
    resources = [resource]
    if (
        created
    ):  # a new profile also gets the board's Q&A history, which every profile embeds
        board = await svc.ensure_board_resource(db, course_id, member.user)
        if board.id != resource.id:
            resources.append(board)

    jobs, views = await _queue_for_profile(db, resources, profile, body.refetch)
    mine = next(v for v in views if v["resource_id"] == resource.id)
    if (resource.id, profile.id) not in jobs:
        raise ConflictError("This resource is already being ingested into that profile")
    await db.commit()
    background.add_task(
        svc.run_ingestions, jobs, refetch=body.refetch, backends=backends
    )
    return mine


@router.post("/ingest-all", response_model=IngestAccepted, status_code=202)
async def ingest_all(
    course_id: int,
    body: IngestRequest,
    member: Staff,
    db: Db,
    background: BackgroundTasks,
    backends: Annotated[Backends, Depends(get_backends)],
) -> dict:
    profile, _ = await resolve_profile(db, course_id, body, backends.embedder)
    await svc.ensure_board_resource(db, course_id, member.user)
    resources = (
        (
            await db.execute(
                select(RagResource)
                .where(RagResource.course_id == course_id)
                .order_by(RagResource.id)
            )
        )
        .scalars()
        .all()
    )
    jobs, views = await _queue_for_profile(db, list(resources), profile, body.refetch)
    await db.commit()
    if jobs:
        background.add_task(
            svc.run_ingestions, jobs, refetch=body.refetch, backends=backends
        )
    return {"ingestions": views}


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------


@router.get("/profiles", response_model=list[ProfileOut])
async def list_profiles(course_id: int, _: Staff, db: Db) -> list[dict]:
    profiles = (
        (
            await db.execute(
                select(RagIngestionProfile)
                .where(RagIngestionProfile.course_id == course_id)
                .order_by(RagIngestionProfile.name)
            )
        )
        .scalars()
        .all()
    )
    done = dict(
        (
            await db.execute(
                select(RagIngestion.profile_id, func.count())
                .where(RagIngestion.status == "DONE")
                .group_by(RagIngestion.profile_id)
            )
        ).all()
    )
    return [
        {
            "name": p.name,
            "embedding_model": p.embedding_model,
            "query_instruction": p.query_instruction,
            "chunking": p.chunking,
            "collection": collection_name(course_id, p.name),
            "resources_ingested": done.get(p.id, 0),
            "created_at": p.created_at,
        }
        for p in profiles
    ]


@router.delete("/profiles/{name}", status_code=204)
async def delete_profile(
    course_id: int,
    name: str,
    _: Staff,
    db: Db,
    backends: Annotated[Backends | None, Depends(get_backends_optional)],
) -> None:
    profile = await get_profile(db, course_id, name)
    if profile is None:
        raise NotFoundError(f"Profile {name!r} not found")
    active = await db.execute(
        select(RagIngestion.id).where(
            RagIngestion.profile_id == profile.id,
            RagIngestion.status.in_(svc.ACTIVE_STATUSES),
        )
    )
    if active.first() is not None:
        raise ConflictError("An ingestion into this profile is still running")
    if backends is None:
        raise ServiceUnavailableError(
            "The vector store is unavailable; try again later"
        )
    try:
        await backends.store.drop_collection(course_id, name)
    except Exception as exc:
        raise ServiceUnavailableError("The vector store could not be reached") from exc
    await db.delete(profile)
