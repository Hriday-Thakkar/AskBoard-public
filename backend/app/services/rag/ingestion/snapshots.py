"""
Source snapshots on disk (docs/design-rag.md section 4.3).

Every ingestion reads from `{root}/{resource_id}/current/`, never from the
network, so profiles built at different times are built from the same bytes.
A new snapshot is written to a temporary directory and swapped in with
renames, so a reader never sees a half-written snapshot. The functions here are
blocking; callers run them with `asyncio.to_thread`.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path

from .errors import IngestionError

MAX_SNAPSHOT_BYTES = 300 * 1024 * 1024

_locks: dict[int, asyncio.Lock] = {}


def resource_lock(resource_id: int) -> asyncio.Lock:
    """One in-process lock per resource: a refetch and an ingestion must not overlap."""
    return _locks.setdefault(resource_id, asyncio.Lock())


def resource_dir(root: Path, resource_id: int) -> Path:
    return root / str(resource_id)


def current_dir(root: Path, resource_id: int) -> Path:
    return resource_dir(root, resource_id) / "current"


def directory_size(directory: Path) -> int:
    return sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())


def compute_revision(directory: Path) -> str:
    """sha256 over the sorted relative paths and bytes of every file in `directory`."""
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        digest.update(path.relative_to(directory).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def write_snapshot(
    root: Path, resource_id: int, populate: Callable[[Path], None]
) -> str:
    """
    Build a new snapshot with `populate(tmp_dir)`, then atomically replace the
    current one. Returns the new snapshot's revision. The old snapshot is kept
    if `populate` raises or the result is too large.
    """
    base = resource_dir(root, resource_id)
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f"current.tmp-{uuid.uuid4().hex}"
    tmp.mkdir()
    try:
        populate(tmp)
        if directory_size(tmp) > MAX_SNAPSHOT_BYTES:
            raise IngestionError(
                f"The source is larger than the {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MB snapshot limit"
            )
        if not any(p.is_file() for p in tmp.rglob("*")):
            raise IngestionError("The source contained no usable files")
        revision = compute_revision(tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise

    current = current_dir(root, resource_id)
    old = base / f"current.old-{uuid.uuid4().hex}"
    if current.exists():
        current.rename(old)
    tmp.rename(current)
    shutil.rmtree(old, ignore_errors=True)
    return revision


def read_snapshot_dir(root: Path, resource_id: int) -> Path | None:
    current = current_dir(root, resource_id)
    return current if current.is_dir() else None


def delete_snapshot(root: Path, resource_id: int) -> None:
    shutil.rmtree(resource_dir(root, resource_id), ignore_errors=True)
    _locks.pop(resource_id, None)
