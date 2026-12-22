"""Unit tests for source snapshots: atomic replacement and change detection."""
from __future__ import annotations

import pytest

from app.services.rag.ingestion.errors import IngestionError
from app.services.rag.ingestion.snapshots import (
    compute_revision,
    current_dir,
    delete_snapshot,
    read_snapshot_dir,
    resource_lock,
    write_snapshot,
)


def populate_with(files: dict[str, bytes]):
    def populate(directory):
        for name, content in files.items():
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    return populate


def test_a_snapshot_is_written_and_readable(tmp_path):
    revision = write_snapshot(tmp_path, 7, populate_with({"page.html": b"<p>hi</p>"}))
    snapshot = read_snapshot_dir(tmp_path, 7)
    assert snapshot == current_dir(tmp_path, 7)
    assert (snapshot / "page.html").read_bytes() == b"<p>hi</p>"
    assert revision == compute_revision(snapshot)


def test_unchanged_content_has_the_same_revision_and_changed_content_does_not(tmp_path):
    first = write_snapshot(tmp_path, 1, populate_with({"a.md": b"one"}))
    again = write_snapshot(tmp_path, 1, populate_with({"a.md": b"one"}))
    changed = write_snapshot(tmp_path, 1, populate_with({"a.md": b"two"}))
    assert first == again
    assert changed != first


def test_the_file_path_is_part_of_the_revision(tmp_path):
    a = write_snapshot(tmp_path, 1, populate_with({"a.md": b"x"}))
    b = write_snapshot(tmp_path, 2, populate_with({"b.md": b"x"}))
    assert a != b


def test_a_failed_refresh_keeps_the_previous_snapshot(tmp_path):
    write_snapshot(tmp_path, 3, populate_with({"a.md": b"original"}))

    def explode(directory):
        (directory / "partial.md").write_bytes(b"half")
        raise IngestionError("network died")

    with pytest.raises(IngestionError):
        write_snapshot(tmp_path, 3, explode)

    assert (read_snapshot_dir(tmp_path, 3) / "a.md").read_bytes() == b"original"
    leftovers = [p.name for p in (tmp_path / "3").iterdir()]
    assert leftovers == ["current"]  # no temp directory left behind


def test_a_snapshot_with_no_files_is_rejected(tmp_path):
    with pytest.raises(IngestionError):
        write_snapshot(tmp_path, 4, populate_with({}))
    assert read_snapshot_dir(tmp_path, 4) is None


def test_deleting_removes_the_directory(tmp_path):
    write_snapshot(tmp_path, 5, populate_with({"a.md": b"x"}))
    delete_snapshot(tmp_path, 5)
    assert not (tmp_path / "5").exists()


def test_one_lock_per_resource():
    assert resource_lock(101) is resource_lock(101)
    assert resource_lock(101) is not resource_lock(102)
