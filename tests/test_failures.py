"""Exercise publication boundaries and failures that can occur after a successful decrypt."""

import os
import sqlite3

import pytest
from conftest import PHRASE

from vaulttrail import database, restore
from vaulttrail.errors import Cancelled, IntegrityError, SourceChanged, UnsafePath, VaultError
from vaulttrail.models import Policy
from vaulttrail.store import Repository


def test_readback_rejects_a_changed_staged_file(vault, source, tmp_path):
    vault.snapshot(source, "first")

    def modify_file(progress):
        if progress.operation == "restore" and progress.path == "zero":
            stage = next(tmp_path.glob(".vaulttrail-restore-*"))
            path = stage / "raw.bin"
            path.write_bytes(b"X" * path.stat().st_size)

    with pytest.raises(IntegrityError, match="Staged file digest"):
        vault.restore("latest", tmp_path / "out", modify_file)
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob(".vaulttrail-restore-*"))
    assert vault.verify().files == 3


def test_write_failure_keeps_the_destination_invisible(vault, source, tmp_path, monkeypatch):
    vault.snapshot(source, "test")

    def full_disk(_fd):
        raise OSError("out of space")

    monkeypatch.setattr(restore.os, "fsync", full_disk)
    with pytest.raises(OSError, match="out of space"):
        vault.restore("latest", tmp_path / "output")
    assert not (tmp_path / "output").exists()
    assert not list(tmp_path.glob(".vaulttrail-restore-*"))


def test_race_on_repository_creation_preserves_the_other_file(tmp_path, monkeypatch):
    original = database.publish

    def conflict(stage, target):
        target.write_bytes(b"existing data")
        original(stage, target)

    monkeypatch.setattr(database, "publish", conflict)
    target = tmp_path / "new.vault"
    with pytest.raises(FileExistsError):
        Repository.create(target, PHRASE)
    assert target.read_bytes() == b"existing data"
    assert not list(tmp_path.glob(".vaulttrail-create-*"))


def test_no_replica_after_cancellation(vault, source, tmp_path):
    vault.snapshot(source, "initial")
    cancel = False

    def stop(progress):
        nonlocal cancel
        cancel = progress.operation == "copy"

    with pytest.raises(Cancelled):
        vault.replica(tmp_path / "copy.vault", stop, cancel=lambda: cancel)
    assert not (tmp_path / "copy.vault").exists()
    assert not list(tmp_path.glob(".vaulttrail-copy-*"))
    assert vault.verify().snapshots == 1


def test_corrupt_reused_chunk_aborts_new_backup(vault, source):
    vault.snapshot(source, "first")
    before = vault.summary()
    vault.db.execute("UPDATE chunks SET payload=zeroblob(length(payload))")
    (source / "added.txt").write_bytes(b"new")
    with pytest.raises(IntegrityError):
        vault.snapshot(source, "second")
    assert vault.summary() == before


def test_exclusive_writer_keeps_a_failed_plan_non_destructive(vault, source):
    vault.snapshot(source, "first")
    (source / "raw.bin").write_bytes(b"changed")
    vault.snapshot(source, "second")
    policy = Policy(last=1)
    plan = vault.plan_prune(policy)
    with pytest.raises(SourceChanged):
        vault.prune(Policy(last=2), plan.confirmation)
    with pytest.raises(Cancelled):
        vault.plan_prune(policy, cancel=lambda: True)
    with pytest.raises(Cancelled):
        vault.prune(policy, plan.confirmation, cancel=lambda: True)
    assert vault.verify().snapshots == 2
    assert vault.plan_prune(policy) == plan


def test_callbacks_cannot_reenter_the_connection(vault, source):
    with pytest.raises(VaultError, match="Nested"):
        vault.snapshot(source, "rolled back", lambda _event: vault.summary())
    assert vault.verify().snapshots == 0
    vault.close()
    with pytest.raises(VaultError, match="closed"):
        vault.summary()


def test_open_never_initializes_an_unrelated_database(tmp_path):
    path = tmp_path / "other.db"
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE unrelated(id integer)")
    finally:
        db.close()
    original = path.read_bytes()
    with pytest.raises(IntegrityError):
        Repository.open(path, PHRASE)
    assert original == path.read_bytes()


def test_hard_link_to_a_vault_cannot_choose_a_different_journal_path(vault, tmp_path):
    alias = tmp_path / "other.vault"
    vault.close()
    os.link(vault.path, alias)
    with pytest.raises(UnsafePath):
        Repository.open(alias, PHRASE)


def test_timestamp_roundtrip_and_metadata_only_diff(vault, source, tmp_path):
    file = source / "notes" / "данные.csv"
    stamp = 1_704_067_200_123_400_000
    os.utime(file, ns=(stamp, stamp))
    os.utime(file.parent, ns=(stamp, stamp))
    initial = vault.snapshot(source, "initial")
    newer = stamp + 15_000_000_000
    os.utime(file, ns=(newer, newer))
    updated = vault.snapshot(source, "newer")
    (change,) = vault.compare(initial.id, updated.id)
    assert change.change == "metadata" and updated.new_bytes == 0
    target = tmp_path / "restore"
    vault.restore(initial.id, target)
    assert (target / "notes" / "данные.csv").stat().st_mtime_ns == stamp
    assert (target / "notes").stat().st_mtime_ns == stamp


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable mode")
def test_private_permissions_and_owner_execute(vault, source, tmp_path):
    (source / "raw.bin").chmod(0o755)
    vault.snapshot(source, "executable")
    vault.restore("latest", tmp_path / "output")
    assert vault.path.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "output/raw.bin").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "output/zero").stat().st_mode & 0o777 == 0o600
