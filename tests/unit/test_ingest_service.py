"""
Service-level tests for ingestion: registration, uploads, snapshots, profiles,
and running an ingestion end to end. They use an in-memory SQLite database and
fake embedding / vector-store backends, so no Docker stack is needed. Real
files from eval/sample_data are ingested the way the comparison harness
expects (uploaded, with a source_url override), so the source_url that the
harness matches against is checked here.
"""
from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.common.exceptions import ConflictError, ServiceUnavailableError, UnprocessableError
from app.config import settings
from app.database import Base
from app.models import Course, Post, Question, RagIngestion, RagResource, User
from app.schemas.rag_ingestion import IngestRequest, ResourceCreate
from app.services.rag.ingestion import ingest_service as svc
from app.services.rag.ingestion import profiles
from app.services.rag.ingestion.errors import IngestionError, UnsafeURLError
from app.services.rag.ingestion.fetchers import FetchedPage
from app.services.rag.ingestion.ports import Backends
from app.services.rag.ingestion.profiles import PRESETS, resolve_profile
from app.services.rag.ingestion.snapshots import current_dir, read_snapshot_dir

SAMPLE = Path(__file__).resolve().parents[2] / "eval" / "sample_data"


# --------------------------------------------------------------------------
# Fakes and fixtures
# --------------------------------------------------------------------------


class FakeEmbedder:
    MODELS = ["sentence-transformers/all-MiniLM-L6-v2", "Alibaba-NLP/gte-Qwen2-1.5B-instruct"]

    def __init__(self, models=None, fail=False):
        self.models, self.fail, self.calls = models or list(self.MODELS), fail, 0

    async def embed_documents(self, model, texts):
        self.calls += 1
        out = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()
            out.append([(b - 128) / 128 for b in digest[:8]])
        return out

    async def list_models(self):
        if self.fail:
            raise ConnectionError("embedding service down")
        return self.models


class FakeStore:
    """An in-memory vector store that records the order of operations."""

    def __init__(self, fail_upsert=False):
        self.collections: dict[tuple[int, str], list] = {}
        self.log: list[tuple] = []
        self.fail_upsert = fail_upsert

    async def upsert_chunks(self, course_id, profile, chunks, embeddings):
        self.log.append(("upsert", profile, {c.metadata["generation"] for c in chunks}))
        if self.fail_upsert:
            half = chunks[: max(1, len(chunks) // 2)]  # a partial write, then the failure
            self.collections.setdefault((course_id, profile), []).extend(half)
            raise RuntimeError("chroma exploded")
        assert len(chunks) == len(embeddings)
        existing = {c.id for c in self.collections.get((course_id, profile), [])}
        store = self.collections.setdefault((course_id, profile), [])
        store.extend(c for c in chunks if c.id not in existing)

    async def delete_resource(self, course_id, profile, resource_id, *, generation_ne=None, generation_eq=None):
        self.log.append(("delete", profile, generation_ne, generation_eq))
        key = (course_id, profile)

        def keep(chunk):
            if chunk.metadata["resource_id"] != resource_id:
                return True
            gen = chunk.metadata["generation"]
            if generation_ne is not None:
                return gen == generation_ne
            if generation_eq is not None:
                return gen != generation_eq
            return False

        self.collections[key] = [c for c in self.collections.get(key, []) if keep(c)]

    async def count(self, course_id, profile, resource_id):
        return sum(1 for c in self.collections.get((course_id, profile), []) if c.metadata["resource_id"] == resource_id)

    async def drop_collection(self, course_id, profile):
        self.collections.pop((course_id, profile), None)

    def chunks(self, course_id, profile):
        return self.collections.get((course_id, profile), [])


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "RAG_DATA_DIR", str(tmp_path / "rag"))
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        user = User(id=str(uuid.uuid4()), username="staff", role="USER")
        course = Course(name="Course", semester="Fall")
        db.add_all([user, course])
        await db.commit()
        ids = (user.id, course.id)
    backends = Backends(embedder=FakeEmbedder(), store=FakeStore())
    yield type("Env", (), {"factory": factory, "user_id": ids[0], "course_id": ids[1], "backends": backends})
    await engine.dispose()


async def public_resolver(host, port, allow_private=False):
    return ["93.184.216.34"]


async def add_upload(env, resource_type, name, filename, content, source_url=None):
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        resource = await svc.create_upload_resource(
            db, env.course_id, user, resource_type=resource_type, name=name,
            upload=svc.UploadedSource(filename, content), source_url=source_url,
        )  # fmt: skip
        await db.commit()
        return resource.id


async def ingest(env, resource_id, profile="sliding-window", preset=None, refetch=False, embedding_model=None):
    """Create/resolve the profile, claim the run and run it to completion."""
    request = IngestRequest(
        profile=profile, preset=preset or ("sliding-window" if profile == "sliding-window" else "type-tailored"),
        refetch=refetch, embedding_model=embedding_model,
    )  # fmt: skip
    async with env.factory() as db:
        resource = await db.get(RagResource, resource_id)
        prof, _ = await resolve_profile(db, env.course_id, request, env.backends.embedder)
        _, claimed = await svc.claim_ingestion(db, resource, prof)
        await db.commit()
        profile_id = prof.id
    assert claimed
    await svc.run_ingestion(resource_id, profile_id, refetch=refetch, backends=env.backends, session_factory=env.factory)
    return profile_id


async def ingestion_row(env, resource_id, profile_id):
    from sqlalchemy import select

    async with env.factory() as db:
        return (
            await db.execute(
                select(RagIngestion).where(
                    RagIngestion.resource_id == resource_id, RagIngestion.profile_id == profile_id
                )
            )
        ).scalar_one()


def sample_repo_zip() -> bytes:
    buffer = io.BytesIO()
    root = SAMPLE / "repo"
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(root).as_posix())
    return buffer.getvalue()


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------


def test_built_in_presets_are_valid():
    profiles.validate_presets()
    assert set(PRESETS) == {"sliding-window", "type-tailored"}
    assert PRESETS["sliding-window"]["embedding_model"] == PRESETS["type-tailored"]["embedding_model"]


def test_collection_names_follow_the_course_and_profile():
    assert profiles.collection_name(3, "sliding-window") == "c3__sliding-window"


async def test_a_new_profile_is_created_from_a_preset(env):
    async with env.factory() as db:
        profile, created = await resolve_profile(
            db, env.course_id, IngestRequest(profile="embedding-alt", preset="sliding-window",
                                              embedding_model="Alibaba-NLP/gte-Qwen2-1.5B-instruct"),
            env.backends.embedder,
        )  # fmt: skip
        assert created
        assert profile.embedding_model == "Alibaba-NLP/gte-Qwen2-1.5B-instruct"
        assert profile.chunking == PRESETS["sliding-window"]["chunking"]
        assert profile.query_instruction.startswith("Instruct:")  # asymmetric model: instruction on queries


async def test_the_baseline_model_needs_no_query_instruction(env):
    async with env.factory() as db:
        profile, _ = await resolve_profile(
            db, env.course_id, IngestRequest(profile="sliding-window", preset="sliding-window"), env.backends.embedder
        )
        assert profile.query_instruction is None


@pytest.mark.parametrize("name", ["foo-", "-foo", "Foo", "a", "has space", "x" * 32, "under_score"])
async def test_invalid_profile_names_are_rejected(env, name):
    async with env.factory() as db:
        with pytest.raises(UnprocessableError, match="Profile names"):
            await resolve_profile(db, env.course_id, IngestRequest(profile=name, preset="sliding-window"), env.backends.embedder)


async def test_a_new_profile_without_a_preset_is_rejected(env):
    async with env.factory() as db:
        with pytest.raises(UnprocessableError, match="choose a preset"):
            await resolve_profile(db, env.course_id, IngestRequest(profile="mine"), env.backends.embedder)


async def test_an_embedding_model_the_service_does_not_serve_is_rejected(env):
    async with env.factory() as db:
        with pytest.raises(UnprocessableError, match="does not serve"):
            await resolve_profile(
                db, env.course_id,
                IngestRequest(profile="mine", preset="sliding-window", embedding_model="not/a-real-model"),
                env.backends.embedder,
            )  # fmt: skip


async def test_an_unreachable_embedding_service_is_a_503(env):
    async with env.factory() as db:
        with pytest.raises(ServiceUnavailableError):
            await resolve_profile(
                db, env.course_id, IngestRequest(profile="mine", preset="sliding-window"), FakeEmbedder(fail=True)
            )


async def test_profiles_are_immutable(env):
    async with env.factory() as db:
        await resolve_profile(db, env.course_id, IngestRequest(profile="baseline", preset="sliding-window"), env.backends.embedder)
        await db.commit()
    async with env.factory() as db:
        same, created = await resolve_profile(
            db, env.course_id, IngestRequest(profile="baseline", preset="sliding-window"), env.backends.embedder
        )
        assert not created
        again, _ = await resolve_profile(db, env.course_id, IngestRequest(profile="baseline"), env.backends.embedder)
        assert again.id == same.id  # naming an existing profile needs no preset
        for conflicting in (
            IngestRequest(profile="baseline", preset="type-tailored"),
            IngestRequest(profile="baseline", embedding_model="Alibaba-NLP/gte-Qwen2-1.5B-instruct"),
            IngestRequest(profile="baseline", query_instruction="something else"),
        ):
            with pytest.raises(ConflictError, match="cannot be changed"):
                await resolve_profile(db, env.course_id, conflicting, env.backends.embedder)


# --------------------------------------------------------------------------
# Registering URL resources
# --------------------------------------------------------------------------


async def test_a_url_resource_is_registered_and_duplicates_are_refused(env):
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        data = ResourceCreate(resource_type="syllabus", name="Syllabus", source_url=" https://example.edu/syllabus ")
        resource = await svc.create_url_resource(db, env.course_id, user, data, resolver=public_resolver)
        assert resource.source_url == "https://example.edu/syllabus" and resource.source_kind == "url"
        # The response is built from the row right after creation: database-generated
        # columns (created_at) must already be loaded, since async sessions cannot lazy-load.
        view = svc.resource_view(resource)
        assert view["created_at"] is not None and view["ingestions"] == []
        await db.commit()
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        with pytest.raises(ConflictError, match="already registered"):
            await svc.create_url_resource(
                db, env.course_id, user,
                ResourceCreate(resource_type="syllabus", name="Other name", source_url="https://example.edu/syllabus"),
                resolver=public_resolver,
            )  # fmt: skip
        with pytest.raises(ConflictError, match="already exists"):
            await svc.create_url_resource(
                db, env.course_id, user,
                ResourceCreate(resource_type="syllabus", name="Syllabus", source_url="https://example.edu/other"),
                resolver=public_resolver,
            )  # fmt: skip


async def test_urls_that_point_inside_the_network_are_refused(env):
    async def blocked(host, port, allow_private=False):
        raise UnsafeURLError("resolves to a blocked address")

    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        with pytest.raises(UnprocessableError, match="blocked"):
            await svc.create_url_resource(
                db, env.course_id, user,
                ResourceCreate(resource_type="schedule", name="S", source_url="http://169.254.169.254/latest"),
                resolver=blocked,
            )  # fmt: skip


@pytest.mark.parametrize(
    "resource_type, url",
    [
        ("syllabus", "ftp://example.edu/file"),
        ("syllabus", "https://user:pw@example.edu/x"),
        ("repository", "https://evil.example.com/group/project.git"),
        ("repository", "http://git.doit.wisc.edu/group/project"),
    ],
)
async def test_unacceptable_urls_are_refused(env, resource_type, url):
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        with pytest.raises(UnprocessableError):
            await svc.create_url_resource(
                db, env.course_id, user, ResourceCreate(resource_type=resource_type, name="X", source_url=url),
                resolver=public_resolver,
            )  # fmt: skip


async def test_url_rules_per_resource_type(env):
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        with pytest.raises(UnprocessableError, match="needs a source_url"):
            await svc.create_url_resource(db, env.course_id, user, ResourceCreate(resource_type="syllabus", name="S"))
        with pytest.raises(UnprocessableError, match="takes no URL"):
            await svc.create_url_resource(
                db, env.course_id, user,
                ResourceCreate(resource_type="historical_qa", name="Q", source_url="https://example.edu"),
            )  # fmt: skip
        board = await svc.create_url_resource(db, env.course_id, user, ResourceCreate(resource_type="historical_qa", name="Board"))
        assert board.source_kind == "board" and board.source_url is None
        with pytest.raises(ConflictError):
            await svc.create_url_resource(db, env.course_id, user, ResourceCreate(resource_type="historical_qa", name="Again"))


async def test_the_board_resource_is_created_once_on_demand(env):
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        first = await svc.ensure_board_resource(db, env.course_id, user)
        second = await svc.ensure_board_resource(db, env.course_id, user)
        assert first.id == second.id and first.name == svc.BOARD_RESOURCE_NAME


# --------------------------------------------------------------------------
# Uploads
# --------------------------------------------------------------------------


async def test_upload_validation(env):
    page = (SAMPLE / "web" / "syllabus.html").read_bytes()
    async with env.factory() as db:
        user = await db.get(User, env.user_id)

        async def attempt(resource_type, filename, content):
            return await svc.create_upload_resource(
                db, env.course_id, user, resource_type=resource_type, name="n",
                upload=svc.UploadedSource(filename, content), source_url=None,
            )  # fmt: skip

        with pytest.raises(UnprocessableError, match=r"\.html"):
            await attempt("syllabus", "syllabus.pdf", page)
        with pytest.raises(UnprocessableError, match="no readable text"):
            await attempt("syllabus", "empty.html", b"<html><body><div id='root'></div></body></html>")
        with pytest.raises(UnprocessableError, match=r"\.zip"):
            await attempt("repository", "repo.tar.gz", b"x")
        with pytest.raises(UnprocessableError, match="not a valid zip"):
            await attempt("repository", "repo.zip", b"not a zip")
        with pytest.raises(UnprocessableError, match="Only syllabus"):
            await attempt("historical_qa", "x.html", page)
        with pytest.raises(UnprocessableError, match="usable file name"):
            await attempt("syllabus", "../.html", page)


async def test_a_failed_upload_leaves_nothing_behind(env):
    with pytest.raises(UnprocessableError):
        await add_upload(env, "repository", "bad", "repo.zip", b"not a zip")
    from sqlalchemy import select

    async with env.factory() as db:
        assert (await db.execute(select(RagResource))).first() is None


async def test_replacing_an_upload_changes_the_revision_and_url_resources_cannot_be_replaced(env):
    page = (SAMPLE / "web" / "syllabus.html").read_bytes()
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", page, "eval/sample_data/web/syllabus.html")
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        before = resource.snapshot_revision
        await svc.replace_upload(db, resource, svc.UploadedSource("syllabus.html", page + b"<!-- changed -->"), None)
        assert resource.snapshot_revision != before
        assert resource.source_url == "eval/sample_data/web/syllabus.html"  # override kept when not supplied

        user = await db.get(User, env.user_id)
        url_resource = await svc.create_url_resource(
            db, env.course_id, user,
            ResourceCreate(resource_type="schedule", name="Sched", source_url="https://example.edu/s"),
            resolver=public_resolver,
        )  # fmt: skip
        with pytest.raises(UnprocessableError, match="re-sync URL resources"):
            await svc.replace_upload(db, url_resource, svc.UploadedSource("a.html", page), None)


# --------------------------------------------------------------------------
# Running an ingestion
# --------------------------------------------------------------------------


async def test_an_uploaded_syllabus_is_ingested_with_the_override_as_its_source(env):
    page = (SAMPLE / "web" / "syllabus.html").read_bytes()
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", page, "eval/sample_data/web/syllabus.html")
    pid = await ingest(env, rid)

    row = await ingestion_row(env, rid, pid)
    assert row.status == "DONE" and row.error is None and row.generation == 1
    chunks = env.backends.store.chunks(env.course_id, "sliding-window")
    assert row.chunk_count == len(chunks) > 5
    # The harness checks `expected_source in source_url`.
    assert {c.metadata["source_url"] for c in chunks} == {"eval/sample_data/web/syllabus.html"}
    assert all("<" not in c.text for c in chunks)
    assert any("5 slip days" in c.text and c.metadata["text_fragment"] for c in chunks)
    assert {c.metadata["resource_type"] for c in chunks} == {"syllabus"}


async def test_the_sample_repository_zip_is_ingested_with_harness_compatible_sources(env):
    rid = await add_upload(env, "repository", "Course repo", "repo.zip", sample_repo_zip(), "eval/sample_data/repo")
    pid = await ingest(env, rid)

    row = await ingestion_row(env, rid, pid)
    assert row.status == "DONE", row.error
    chunks = env.backends.store.chunks(env.course_id, "sliding-window")
    by_type = {t: [c for c in chunks if c.metadata["resource_type"] == t] for t in ("repo_markdown", "repo_pdf")}
    assert by_type["repo_markdown"] and by_type["repo_pdf"]

    sources = {c.metadata["source_url"] for c in chunks}
    for expected in (
        "eval/sample_data/repo/p1-side-scroller/instructions.md",  # ground truth q06
        "eval/sample_data/repo/p2-buzzer/instructions.md",  # q07
        "eval/sample_data/repo/p2-buzzer/docs/realtime.md",  # q08
        "eval/sample_data/repo/lecture-10/slides.pdf",  # q09-q11
    ):
        assert expected in sources
    md = next(c for c in by_type["repo_markdown"] if c.metadata["source_path"] == "p2-buzzer/docs/realtime.md")
    assert 1 <= md.metadata["line_start"] <= md.metadata["line_end"] and md.metadata["citation_kind"] == "line_range"
    pdf = by_type["repo_pdf"][0]
    assert pdf.metadata["citation_kind"] == "page" and 1 <= pdf.metadata["page"] <= 19


async def test_a_second_profile_gets_its_own_collection_and_leaves_the_first_alone(env):
    page = (SAMPLE / "web" / "syllabus.html").read_bytes()
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", page, "eval/sample_data/web/syllabus.html")
    await ingest(env, rid, "sliding-window")
    first = list(env.backends.store.chunks(env.course_id, "sliding-window"))
    await ingest(env, rid, "type-tailored")

    assert env.backends.store.chunks(env.course_id, "sliding-window") == first  # untouched
    tailored = env.backends.store.chunks(env.course_id, "type-tailored")
    assert tailored and {c.metadata["profile"] for c in tailored} == {"type-tailored"}
    assert {c.metadata["profile"] for c in first} == {"sliding-window"}


async def test_reingesting_swaps_generations_without_ever_emptying_the_collection(env):
    page = (SAMPLE / "web" / "syllabus.html").read_bytes()
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", page, "eval/sample_data/web/syllabus.html")
    pid = await ingest(env, rid)
    count_before = len(env.backends.store.chunks(env.course_id, "sliding-window"))
    env.backends.store.log.clear()

    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        profile = await db.get(profiles.RagIngestionProfile, pid)
        _, claimed = await svc.claim_ingestion(db, resource, profile)
        await db.commit()
    assert claimed
    await svc.run_ingestion(rid, pid, refetch=False, backends=env.backends, session_factory=env.factory)

    ops = [entry[0] for entry in env.backends.store.log]
    assert ops == ["upsert", "delete"]  # write the new generation first, then drop the old one
    assert env.backends.store.log[1][2] == 2  # delete everything that is not generation 2
    chunks = env.backends.store.chunks(env.course_id, "sliding-window")
    assert len(chunks) == count_before and {c.metadata["generation"] for c in chunks} == {2}
    assert (await ingestion_row(env, rid, pid)).generation == 2


async def test_a_failed_run_keeps_the_previous_generation_and_removes_its_partial_chunks(env):
    page = (SAMPLE / "web" / "syllabus.html").read_bytes()
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", page, "eval/sample_data/web/syllabus.html")
    pid = await ingest(env, rid)
    good = list(env.backends.store.chunks(env.course_id, "sliding-window"))

    env.backends.store.fail_upsert = True
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        profile = await db.get(profiles.RagIngestionProfile, pid)
        await svc.claim_ingestion(db, resource, profile)
        await db.commit()
    await svc.run_ingestion(rid, pid, refetch=False, backends=env.backends, session_factory=env.factory)

    row = await ingestion_row(env, rid, pid)
    assert row.status == "FAILED"
    assert "chroma exploded" not in row.error  # no internal detail leaks to staff
    assert env.backends.store.chunks(env.course_id, "sliding-window") == good  # previous generation intact
    assert row.chunk_count == len(good)


async def test_a_source_with_no_text_fails_with_a_clear_message(env):
    rid = await add_upload(env, "repository", "Empty", "notes.md", b"# T\n")  # too short to matter but valid
    # An empty markdown file yields no chunks.
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        resource_dir = current_dir(svc.data_root(), rid)
        (resource_dir / "notes.md").write_text("")
        resource.snapshot_revision = "x"
        await db.commit()
    pid = await ingest(env, rid)
    row = await ingestion_row(env, rid, pid)
    assert row.status == "FAILED" and "no text" in row.error


async def test_unreadable_repository_files_are_skipped_with_a_note(env):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("good.md", "# Guide\n" + "This file has plenty of words to be a real section. " * 5)
        archive.writestr("broken.pdf", b"not really a pdf")
    rid = await add_upload(env, "repository", "Repo", "repo.zip", buffer.getvalue())
    pid = await ingest(env, rid)
    row = await ingestion_row(env, rid, pid)
    assert row.status == "DONE" and row.chunk_count >= 1
    assert "broken.pdf" in row.error and row.error.startswith("Skipped files")


async def test_the_semantic_profile_embeds_during_chunking(env):
    page = (SAMPLE / "web" / "schedule.html").read_bytes()
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    calls_before = env.backends.embedder.calls
    pid = await ingest(env, rid, "type-tailored")
    assert (await ingestion_row(env, rid, pid)).status == "DONE"
    assert env.backends.embedder.calls - calls_before > 1  # sentence units, then the finished chunks
    del page


# --------------------------------------------------------------------------
# Claiming, staleness, deleting, recovery
# --------------------------------------------------------------------------


async def test_only_one_run_can_be_claimed_at_a_time(env):
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        profile, _ = await resolve_profile(db, env.course_id, IngestRequest(profile="baseline", preset="sliding-window"), env.backends.embedder)
        _, first = await svc.claim_ingestion(db, resource, profile)
        _, second = await svc.claim_ingestion(db, resource, profile)
        assert first is True and second is False


async def test_a_refetch_leaves_other_profiles_stale(env, monkeypatch):
    page_v1 = (SAMPLE / "web" / "syllabus.html").read_bytes()
    page_v2 = page_v1.replace(b"5 slip days", b"6 slip days")

    async def fake_fetch(url, **kwargs):
        return FetchedPage(final_url="https://example.edu/syllabus", content=fake_fetch.content, content_type="text/html")

    fake_fetch.content = page_v1
    monkeypatch.setattr(svc, "fetch_web", fake_fetch)
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        resource = await svc.create_url_resource(
            db, env.course_id, user,
            ResourceCreate(resource_type="syllabus", name="Syllabus", source_url="https://example.edu/syllabus"),
            resolver=public_resolver,
        )  # fmt: skip
        await db.commit()
        rid = resource.id

    pid_a = await ingest(env, rid, "sliding-window")  # first ingestion fetches the page
    pid_b = await ingest(env, rid, "type-tailored")  # reuses the same snapshot
    chunks_a = env.backends.store.chunks(env.course_id, "sliding-window")
    assert {c.metadata["source_url"] for c in chunks_a} == {"https://example.edu/syllabus"}
    assert any("5 slip days" in c.text for c in chunks_a)

    fake_fetch.content = page_v2
    await ingest(env, rid, "type-tailored", refetch=True)  # only profile B re-synced

    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        view_a = await svc.ingestion_view(resource, await _load_ing(db, rid, pid_a), env.backends)
        view_b = await svc.ingestion_view(resource, await _load_ing(db, rid, pid_b), env.backends)
    assert view_a["stale"] is True and view_b["stale"] is False
    assert any("5 slip days" in c.text for c in env.backends.store.chunks(env.course_id, "sliding-window"))
    assert any("6 slip days" in c.text for c in env.backends.store.chunks(env.course_id, "type-tailored"))
    assert not any("5 slip days" in c.text for c in env.backends.store.chunks(env.course_id, "type-tailored"))


async def _load_ing(db, rid, pid):
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    return (
        await db.execute(
            select(RagIngestion).options(selectinload(RagIngestion.profile)).where(
                RagIngestion.resource_id == rid, RagIngestion.profile_id == pid
            )
        )
    ).scalar_one()


async def test_the_view_flags_a_collection_that_lost_its_chunks(env):
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    pid = await ingest(env, rid)
    env.backends.store.collections.clear()  # e.g. the chroma volume was lost
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        view = await svc.ingestion_view(resource, await _load_ing(db, rid, pid), env.backends)
    assert view["status"] == "DONE" and view["indexed_chunks"] == 0 and view["needs_reingest"] is True


async def test_a_cloned_repository_cites_the_commit_permalink(env, monkeypatch):
    async def fake_clone(url, dest, **kwargs):
        (dest / "docs").mkdir(parents=True)
        (dest / "docs" / "guide.md").write_text("# Guide\n" + "Clone and run the stack with compose. " * 12)
        (dest / "ignore.py").write_text("print(1)")
        return "c0ffee" * 6 + "abcd"

    monkeypatch.setattr(svc, "clone_repo", fake_clone)
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        resource = await svc.create_url_resource(
            db, env.course_id, user,
            ResourceCreate(resource_type="repository", name="Repo", source_url="https://git.doit.wisc.edu/group/course.git"),
            resolver=public_resolver,
        )  # fmt: skip
        await db.commit()
        rid = resource.id
    pid = await ingest(env, rid)
    row = await ingestion_row(env, rid, pid)
    assert row.status == "DONE", row.error
    chunk = env.backends.store.chunks(env.course_id, "sliding-window")[0]
    sha = "c0ffee" * 6 + "abcd"
    assert chunk.metadata["source_url"] == f"https://git.doit.wisc.edu/group/course/-/blob/{sha}/docs/guide.md"
    assert chunk.metadata["commit_sha"] == sha and chunk.metadata["source_path"] == "docs/guide.md"
    assert not (current_dir(svc.data_root(), rid) / "ignore.py").exists()


async def test_uploaded_resources_cannot_be_refetched(env):
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    pid = await ingest(env, rid, refetch=False)
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        with pytest.raises(IngestionError, match="cannot be re-fetched"):
            await svc.refresh_snapshot(db, resource)
    del pid


async def test_deleting_a_resource_removes_chunks_in_every_profile_and_its_snapshot(env):
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    await ingest(env, rid, "sliding-window")
    await ingest(env, rid, "type-tailored")
    assert read_snapshot_dir(svc.data_root(), rid) is not None

    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        await svc.delete_resource(db, resource, env.backends)
        await db.commit()
    assert env.backends.store.chunks(env.course_id, "sliding-window") == []
    assert env.backends.store.chunks(env.course_id, "type-tailored") == []
    assert read_snapshot_dir(svc.data_root(), rid) is None
    async with env.factory() as db:
        assert await db.get(RagResource, rid) is None


async def test_a_resource_with_a_running_ingestion_cannot_be_deleted(env):
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        profile, _ = await resolve_profile(db, env.course_id, IngestRequest(profile="baseline", preset="sliding-window"), env.backends.embedder)
        await svc.claim_ingestion(db, resource, profile)  # PENDING
        with pytest.raises(ConflictError, match="still running"):
            await svc.delete_resource(db, resource, env.backends)


async def test_a_restart_fails_runs_that_were_in_flight(env):
    rid = await add_upload(env, "syllabus", "Syllabus", "syllabus.html", (SAMPLE / "web" / "syllabus.html").read_bytes())
    async with env.factory() as db:
        resource = await db.get(RagResource, rid)
        profile, _ = await resolve_profile(db, env.course_id, IngestRequest(profile="baseline", preset="sliding-window"), env.backends.embedder)
        row, _ = await svc.claim_ingestion(db, resource, profile)
        row.status = "RUNNING"
        await db.commit()
        pid = profile.id
    assert await svc.recover_stuck_ingestions(env.factory) == 1
    row = await ingestion_row(env, rid, pid)
    assert row.status == "FAILED" and "restart" in row.error


# --------------------------------------------------------------------------
# Historical Q&A
# --------------------------------------------------------------------------


async def add_thread(env, title, *, status="OPEN", answers=(), accepted_index=None):
    async with env.factory() as db:
        question = Question(course_id=env.course_id, author_user_id=env.user_id, title=title, body=f"{title} body", status=status)
        db.add(question)
        await db.flush()
        for i, (body, role) in enumerate(answers):
            db.add(Post(question_id=question.id, author_user_id=env.user_id, author_role=role, kind="ANSWER",
                        body=body, is_accepted=(i == accepted_index)))  # fmt: skip
        await db.commit()
        return question.id


async def test_board_history_ingests_only_accepted_or_closed_threads(env):
    # (AI posts cannot be stored until the `AI` author role migration exists; their
    # exclusion is covered by the thread_answer_text unit tests in test_chunkers.py.)
    accepted = await add_thread(env, "Accepted one", answers=[("good answer", "STAFF")], accepted_index=0)
    closed = await add_thread(env, "Closed one", status="CLOSED", answers=[("staff reply", "STAFF"), ("peer reply", "STUDENT")])
    await add_thread(env, "Open and unanswered", answers=[("meh", "STUDENT")])
    await add_thread(env, "Closed with no answers", status="CLOSED")

    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        board = await svc.ensure_board_resource(db, env.course_id, user)
        await db.commit()
        bid = board.id
    pid = await ingest(env, bid)  # first ingestion reads the board into a snapshot
    row = await ingestion_row(env, bid, pid)
    assert row.status == "DONE", row.error

    chunks = env.backends.store.chunks(env.course_id, "sliding-window")
    assert {c.metadata["thread_id"] for c in chunks} == {accepted, closed}
    by_thread = {c.metadata["thread_id"]: c for c in chunks}
    assert by_thread[accepted].text.endswith("A: good answer")
    assert "staff reply" in by_thread[closed].text and "peer reply" in by_thread[closed].text
    assert by_thread[accepted].metadata["source_url"] == f"/student/questions/{accepted}"
    assert by_thread[accepted].metadata["citation_kind"] == "thread"


async def test_syncing_the_board_picks_up_newly_resolved_threads_and_marks_other_profiles_stale(env):
    await add_thread(env, "First", answers=[("a1", "STAFF")], accepted_index=0)
    async with env.factory() as db:
        user = await db.get(User, env.user_id)
        board = await svc.ensure_board_resource(db, env.course_id, user)
        await db.commit()
        bid = board.id
    pid_a = await ingest(env, bid, "sliding-window")
    await ingest(env, bid, "type-tailored")
    assert len(env.backends.store.chunks(env.course_id, "type-tailored")) == 1

    await add_thread(env, "Second", answers=[("a2", "STAFF")], accepted_index=0)
    await ingest(env, bid, "type-tailored", refetch=True)

    assert len(env.backends.store.chunks(env.course_id, "type-tailored")) == 2
    assert len(env.backends.store.chunks(env.course_id, "sliding-window")) == 1  # profile A not rebuilt
    async with env.factory() as db:
        resource = await db.get(RagResource, bid)
        view = await svc.ingestion_view(resource, await _load_ing(db, bid, pid_a), env.backends)
    assert view["stale"] is True
    snapshot = json.loads((current_dir(svc.data_root(), bid) / svc.THREADS_FILE).read_text())
    assert len(snapshot) == 2

