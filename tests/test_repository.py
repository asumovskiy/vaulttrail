import os
import random
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from conftest import PHRASE

from vaulttrail.errors import (
    Cancelled,
    IntegrityError,
    SourceChanged,
    UnlockError,
    UnsafePath,
    VaultError,
)
from vaulttrail.models import Policy
from vaulttrail.store import Repository


def tree(root: Path):
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def test_restore_old_new_and_empty_directories(vault, source, tmp_path):
    first = vault.snapshot(source, "baseline")
    baseline = tree(source)
    (source / "raw.bin").write_bytes(b"new")
    (source / "zero").unlink()
    (source / "file.txt").write_text("hello")
    latest = vault.snapshot(source, "updated")
    assert first.files == 3 and first.directories == 2
    diff = {d.path: d.change for d in vault.compare(first.id[:8], latest.id)}
    assert diff == {"zero": "removed", "file.txt": "added", "raw.bin": "modified"}
    vault.restore(first.id, tmp_path / "first")
    assert tree(tmp_path / "first") == baseline
    result = vault.restore("latest", tmp_path / "last")
    assert tree(tmp_path / "last") == tree(source)
    assert result.bytes_written == latest.logical_bytes
    assert vault.verify().files == 6 and vault.verify(first.id).files == 3
    assert vault.summary().file_bytes == vault.path.stat().st_size
    assert vault.summary().logical_bytes == first.logical_bytes + latest.logical_bytes


def test_repeated_and_shifted_content_is_reused(vault, source):
    data = random.Random(1234).randbytes(12 * 1024 * 1024)
    (source / "data").write_bytes(data)
    (source / "duplicate").write_bytes(data)
    one = vault.snapshot(source, "one")
    two = vault.snapshot(source, "two")
    assert one.new_chunks == one.chunks
    assert one.stored_bytes == one.new_bytes == vault.summary().stored_bytes
    assert two.new_bytes == two.new_chunks == 0 and two.stored_bytes == one.stored_bytes
    (source / "duplicate").write_bytes(b"prefix" + data)
    three = vault.snapshot(source, "three")
    assert 0 < three.new_bytes < one.new_bytes // 4
    assert three.new_chunks <= 3
    assert vault.summary().stored_bytes == one.new_bytes + three.new_bytes
    assert vault.verify().chunks == one.chunks + three.new_chunks


def test_names_plaintext_and_labels_are_not_present_on_disk(vault, source):
    name = "2026-synthetic-name-must-not-leak.txt"
    material = b"this unique synthetic content is private"
    (source / name).write_bytes(material)
    label = "Synthetic archived copy label"
    vault.snapshot(source, label)
    vault.close()
    raw = vault.path.read_bytes()
    for item in [label.encode(), material, name.encode(), PHRASE.encode()]:
        assert item not in raw


def test_key_rotation_preserves_payloads_and_closes_stale_sessions(vault, source):
    vault.snapshot(source, "sample")
    before = vault.summary()
    data = list(vault.db.execute("SELECT * FROM chunks"))
    new = "a different synthetic passphrase"
    with Repository.open(vault.path, PHRASE) as other:
        other.change_password(new)
        assert other.summary().anchor != before.anchor
        assert data == list(other.db.execute("SELECT * FROM chunks"))
        with pytest.raises(SourceChanged):
            vault.snapshot(source, "late")
    with pytest.raises(UnlockError):
        Repository.open(vault.path, PHRASE)
    with Repository.open(vault.path, new, read_only=True) as fresh:
        assert fresh.verify().files == 3
        with pytest.raises(VaultError, match="read-only"):
            fresh.snapshot(source, "no write")


def test_matching_external_anchor_and_copy(vault, source, tmp_path):
    vault.snapshot(source, "original")
    anchor = vault.summary().anchor
    result = vault.replica(tmp_path / "second.vault")
    assert result.anchor == anchor
    vault.pin("latest")
    with pytest.raises(IntegrityError, match="anchor"):
        vault.verify(anchor=anchor)
    with Repository.open(tmp_path / "second.vault", PHRASE, read_only=True) as replica:
        assert replica.verify(anchor=anchor) == result
        replica.restore("latest", tmp_path / "from-copy")
        assert tree(tmp_path / "from-copy") == tree(source)
    with pytest.raises(UnsafePath):
        vault.replica(tmp_path / "second.vault")


def test_selective_restore_preserves_parents(vault, source, tmp_path):
    vault.snapshot(source, "base")
    for i, path in enumerate(("notes/данные.csv", "notes")):
        target = tmp_path / str(i)
        stats = vault.restore("latest", target, subtree=path)
        assert stats.files == stats.directories == 1
        assert tree(target / "notes") == tree(source / "notes")
        assert not (target / "raw.bin").exists()
    with pytest.raises(UnsafePath):
        vault.restore("latest", tmp_path / "absent", subtree="missing")
    assert not (tmp_path / "absent").exists()


def test_no_data_case_and_ambiguous_or_short_selectors(vault, source, tmp_path):
    assert vault.verify().snapshots == 0
    with pytest.raises(VaultError):
        vault.manifest("latest")
    one = vault.snapshot(source / "empty", "empty")
    assert one.new_chunks == 0 and one.files == 0
    with pytest.raises(VaultError):
        vault.restore(one.id[:3], tmp_path / "out")
    vault.restore("latest", tmp_path / "out")
    assert tree(tmp_path / "out") == {}
    with pytest.raises(VaultError):
        vault.snapshot(source, "  ")


def test_no_overwrite_even_when_destination_appears_late(vault, source, tmp_path):
    vault.snapshot(source, "before")
    target = tmp_path / "out"

    def claim(p):
        if p.operation == "restore" and not target.exists():
            target.mkdir()

    with pytest.raises(FileExistsError):
        vault.restore("latest", target, claim)
    assert list(target.iterdir()) == []
    assert not list(tmp_path.glob(".vaulttrail-restore-*"))
    with pytest.raises(UnsafePath):
        vault.restore("latest", target)
    with pytest.raises(UnsafePath):
        Repository.create(vault.path, PHRASE)


def test_skips_neither_links_nor_nested_repository(vault, source, tmp_path):
    with pytest.raises(UnsafePath):
        vault.snapshot(tmp_path, "nested")
    os.link(vault.path, source / "alias")
    with pytest.raises(UnsafePath):
        vault.snapshot(source, "linked")
    assert vault.summary().generation == 0


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows may require elevated privileges"
)
def test_symlinks_and_special_files_are_rejected(vault, source):
    link = source / "pointer"
    link.symlink_to(source / "raw.bin")
    with pytest.raises(UnsafePath):
        vault.snapshot(source, "symlink")
    link.unlink()
    os.mkfifo(link)
    with pytest.raises(UnsafePath):
        vault.snapshot(source, "fifo")


def test_detects_late_change_and_rolls_back(vault, source):
    def modify(p):
        if p.operation == "backup" and p.processed > 0:
            (source / "late").touch()

    with pytest.raises(SourceChanged):
        vault.snapshot(source, "changing", modify)
    assert vault.verify().snapshots == vault.summary().unique_chunks == 0


def test_cancel_before_commit_and_before_restore_publication(vault, source, tmp_path):
    cancel = False

    def progress(p):
        nonlocal cancel
        if p.operation == "commit" or (p.operation == "restore" and p.processed > 0):
            cancel = True

    with pytest.raises(Cancelled):
        vault.snapshot(source, "cancelled", progress, cancel=lambda: cancel)
    assert vault.verify().snapshots == 0
    snap = vault.snapshot(source, "next")
    cancel = False
    with pytest.raises(Cancelled):
        vault.restore(snap.id, tmp_path / "incomplete", progress, cancel=lambda: cancel)
    assert not (tmp_path / "incomplete").exists()
    assert not list(tmp_path.glob(".vaulttrail-restore-*"))


@pytest.mark.parametrize("table", ["chunks", "manifests"])
def test_damaged_records_abort_restore_replica_and_prune(vault, source, tmp_path, table):
    vault.snapshot(source, "first")
    vault.snapshot(source, "second")
    plan = vault.plan_prune(Policy(last=1))
    vault.db.execute(f"UPDATE {table} SET payload=zeroblob(length(payload))")
    with pytest.raises(IntegrityError):
        vault.verify()
    with pytest.raises(IntegrityError):
        vault.restore("latest", tmp_path / "damaged")
    with pytest.raises(IntegrityError):
        vault.replica(tmp_path / "bad-copy")
    with pytest.raises(IntegrityError):
        vault.prune(plan.policy, plan.confirmation)
    assert not (tmp_path / "damaged").exists() and not (tmp_path / "bad-copy").exists()
    assert len(vault.summary().snapshots) == 2


def test_missing_shared_object_and_orphan_detection(vault, source):
    vault.snapshot(source, "before")
    vault.db.execute("INSERT INTO chunks VALUES(randomblob(32),randomblob(75))")
    with pytest.raises(IntegrityError, match="Unreferenced"):
        vault.verify()
    vault.db.execute("DELETE FROM chunks")
    with pytest.raises(IntegrityError, match="Missing"):
        vault.verify()


def test_damaged_catalog_cannot_be_opened(vault):
    vault.close()
    with closing(sqlite3.connect(vault.path)) as db, db:
        db.execute("UPDATE header SET catalog=zeroblob(length(catalog))")
    with pytest.raises(IntegrityError):
        Repository.open(vault.path, PHRASE)


def test_pin_and_prune_after_reopening(vault, source, tmp_path):
    one = vault.snapshot(source, "one")
    old = vault.plan_prune(Policy(last=1))
    vault.pin(one.id)
    second = source / "extra"
    second.write_bytes(random.Random(11).randbytes(2 * 1024 * 1024))
    two = vault.snapshot(source, "two")
    second.unlink()
    three = vault.snapshot(source, "three")
    with pytest.raises(SourceChanged):
        vault.prune(old.policy, old.confirmation)
    plan = vault.plan_prune(Policy(last=1))
    assert plan.keep == (one.id, three.id) and plan.remove == (two.id,)
    assert plan.removable_chunks == two.new_chunks and plan.reclaim_bytes == two.new_bytes
    size = vault.summary().file_bytes
    vault.close()
    with Repository.open(vault.path, PHRASE) as fresh:
        assert fresh.prune(plan.policy, plan.confirmation) == plan
        assert fresh.verify().snapshots == 2
        assert fresh.compact() < size
        fresh.restore(one.id, tmp_path / "output")
        assert tree(tmp_path / "output") == tree(source)
        with pytest.raises(SourceChanged):
            fresh.prune(plan.policy, plan.confirmation)
