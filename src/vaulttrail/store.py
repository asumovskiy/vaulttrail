"""Repository operations. Each public operation sees a single consistent catalog generation."""

import hashlib
import hmac
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from .crypto import Keys
from .database import (
    ChunkWriter,
    Header,
    connect,
    create_file,
    header,
    read_catalog,
    read_manifest,
    transaction,
    write_catalog,
)
from .errors import Cancelled, IntegrityError, SourceChanged, VaultError
from .models import (
    Catalog,
    Difference,
    Label,
    Manifest,
    Plan,
    Policy,
    Restored,
    Snapshot,
    Summary,
    Verified,
    differences,
    retained,
)
from .paths import new_path, publish, sync_directory
from .restore import restore_tree, verified_blocks
from .source import Observer, Progress, capture, quiet

Cancel = Callable[[], bool]
_label: TypeAdapter[str] = TypeAdapter(Label)


def never() -> bool:
    return False


def check_cancel(cancel: Cancel) -> None:
    if cancel():
        raise Cancelled("Operation cancelled before publication")


def select(catalog: Catalog, selector: str) -> Snapshot:
    if not catalog.snapshots:
        raise VaultError("Repository has no snapshots")
    if selector == "latest":
        return catalog.snapshots[-1]
    if len(selector) < 8:
        raise VaultError("Use latest or at least eight characters of a snapshot ID")
    matches = [s for s in catalog.snapshots if s.id.startswith(selector.lower())]
    if len(matches) != 1:
        raise VaultError("Snapshot not found or prefix is ambiguous; use the full ID")
    return matches[0]


class Repository:
    def __init__(
        self, path: Path, db: sqlite3.Connection, keys: Keys, envelope: bytes, read_only: bool
    ):
        self.path = path
        self.db = db
        self._keys = keys
        self._envelope = envelope
        self._read_only = read_only
        self._closed = False

    @classmethod
    def create(cls, path: Path, password: str) -> "Repository":
        return cls.open(create_file(path, password), password)

    @classmethod
    def open(cls, path: Path, password: str, *, read_only: bool = False) -> "Repository":
        db = connect(path, read_only)
        try:
            with transaction(db):
                current = header(db)
                keys = Keys.unlock(current.repository, current.envelope, password)
                read_catalog(keys, current)
            return cls(path.resolve(strict=True), db, keys, current.envelope, read_only)
        except BaseException:
            db.close()
            raise

    def close(self) -> None:
        if not self._closed:
            self.db.close()
            self._closed = True

    def __enter__(self) -> "Repository":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @contextmanager
    def _session(self, *, write: bool = False) -> Iterator[tuple[Catalog, Header]]:
        if self._closed:
            raise VaultError("Repository is closed")
        if write and self._read_only:
            raise VaultError("Repository is open read-only")
        with transaction(self.db, write=write):
            current = header(self.db)
            if current.repository != self._keys.repository or current.envelope != self._envelope:
                raise SourceChanged("Repository key envelope changed. Reopen the repository.")
            yield read_catalog(self._keys, current), current

    def summary(self) -> Summary:
        with self._session() as (catalog, current):
            row = self.db.execute(
                "SELECT count(*),coalesce(sum(length(payload)),0) FROM chunks"
            ).fetchone()
            return Summary(
                repository=current.repository.hex(),
                generation=catalog.generation,
                snapshots=catalog.snapshots,
                unique_chunks=row[0],
                stored_bytes=row[1],
                logical_bytes=sum(s.logical_bytes for s in catalog.snapshots),
                file_bytes=self.path.stat().st_size,
                anchor=current.anchor,
            )

    def snapshot(
        self, source: Path, label: str, notify: Observer = quiet, *, cancel: Cancel = never
    ) -> Snapshot:
        try:
            name = _label.validate_python(label)
        except ValidationError as error:
            raise VaultError("Provide a label with 1 to 96 printable characters") from error

        def observe(progress: Progress) -> None:
            check_cancel(cancel)
            notify(progress)

        with self._session(write=True) as (catalog, current):
            check_cancel(cancel)
            writer = ChunkWriter(self.db, self._keys)
            entries = capture(source, self.path, writer.save, observe)
            identifier = uuid4().bytes
            manifest = Manifest(id=identifier.hex(), entries=entries)
            raw = manifest.model_dump_json().encode()
            box = self._keys.encrypt_manifest(identifier, raw)
            self.db.execute("INSERT INTO manifests VALUES(?,?)", (identifier, box))
            files = sum(e.kind == "file" for e in entries)
            created = datetime.now(timezone.utc)
            if catalog.snapshots and created < catalog.snapshots[-1].created:
                raise VaultError("Clock moved backwards since the latest snapshot")
            snapshot = Snapshot(
                id=manifest.id,
                label=name,
                created=created,
                files=files,
                directories=len(entries) - files,
                logical_bytes=sum(e.size for e in entries),
                new_bytes=writer.new_bytes,
                stored_bytes=writer.stored_bytes,
                chunks=len(writer.seen),
                new_chunks=writer.new_chunks,
                manifest_digest=hashlib.sha256(raw).hexdigest(),
            )
            write_catalog(
                self.db, self._keys, current.envelope, catalog, (*catalog.snapshots, snapshot)
            )
            notify(Progress("commit", name, 1, 1))
            check_cancel(cancel)
        return snapshot

    def manifest(self, selector: str) -> Manifest:
        with self._session() as (catalog, _):
            return read_manifest(self.db, self._keys, select(catalog, selector))

    def compare(self, left: str, right: str) -> tuple[Difference, ...]:
        with self._session() as (catalog, _):
            a = read_manifest(self.db, self._keys, select(catalog, left))
            b = read_manifest(self.db, self._keys, select(catalog, right))
            return tuple(differences(a, b))

    def restore(
        self,
        selector: str,
        destination: Path,
        notify: Observer = quiet,
        *,
        subtree: str | None = None,
        cancel: Cancel = never,
    ) -> Restored:
        with self._session() as (catalog, _):
            manifest = read_manifest(self.db, self._keys, select(catalog, selector))
            return restore_tree(
                self.db,
                self._keys,
                manifest,
                destination,
                subtree,
                notify,
                lambda: check_cancel(cancel),
            )

    def _verify(
        self,
        snapshots: tuple[Snapshot, ...],
        anchor: str,
        full: bool,
        notify: Observer,
        cancel: Cancel,
    ) -> Verified:
        check_cancel(cancel)
        if full and self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise IntegrityError("SQLite consistency check failed")
        expected: set[str] = set()
        total = sum(s.logical_bytes for s in snapshots)
        read = files = 0
        for snap in snapshots:
            manifest = read_manifest(self.db, self._keys, snap)
            for entry in manifest.entries:
                check_cancel(cancel)
                if entry.kind == "file":
                    for raw in verified_blocks(self.db, self._keys, entry):
                        check_cancel(cancel)
                        read += len(raw)
                        notify(Progress("verify", entry.path, read, total))
                    files += 1
                    expected.update(entry.chunks)
        if full:
            # All referenced IDs were read above. Matching cardinalities rule out orphans.
            chunks = self.db.execute("SELECT count(*) FROM chunks").fetchone()[0]
            manifests = self.db.execute("SELECT count(*) FROM manifests").fetchone()[0]
            if chunks != len(expected) or manifests != len(snapshots):
                raise IntegrityError("Unreferenced encrypted records detected")
        check_cancel(cancel)
        return Verified(
            snapshots=len(snapshots),
            files=files,
            bytes_read=read,
            chunks=len(expected),
            anchor=anchor,
        )

    def verify(
        self,
        selector: str | None = None,
        notify: Observer = quiet,
        *,
        anchor: str | None = None,
        cancel: Cancel = never,
    ) -> Verified:
        with self._session() as (catalog, current):
            if anchor is not None and anchor != current.anchor:
                raise IntegrityError("Catalog differs from the supplied anchor")
            snapshots = catalog.snapshots if selector is None else (select(catalog, selector),)
            return self._verify(snapshots, current.anchor, selector is None, notify, cancel)

    def change_password(self, new_password: str) -> None:
        envelope = self._keys.wrap(new_password)
        with self._session(write=True) as (catalog, _):
            write_catalog(self.db, self._keys, envelope, catalog, catalog.snapshots)
        self._envelope = envelope

    def pin(self, selector: str, pinned: bool = True) -> Snapshot:
        with self._session(write=True) as (catalog, current):
            snap = select(catalog, selector)
            if snap.pinned == pinned:
                return snap
            changed = snap.model_copy(update={"pinned": pinned})
            rows = tuple(changed if s.id == snap.id else s for s in catalog.snapshots)
            write_catalog(self.db, self._keys, current.envelope, catalog, rows)
        return changed

    def _plan(
        self, catalog: Catalog, anchor: str, policy: Policy, cancel: Cancel
    ) -> tuple[Plan, set[str]]:
        keep = retained(catalog.snapshots, policy)
        remove = tuple(s.id for s in catalog.snapshots if s.id not in keep)
        preserved: set[str] = set()
        candidates: set[str] = set()
        for snap in catalog.snapshots:
            check_cancel(cancel)
            target = preserved if snap.id in keep else candidates
            for entry in read_manifest(self.db, self._keys, snap).entries:
                target.update(entry.chunks)
        dead = candidates - preserved
        reclaim = 0
        for identifier in dead:
            check_cancel(cancel)
            row = self.db.execute(
                "SELECT length(payload) FROM chunks WHERE id=?", (bytes.fromhex(identifier),)
            ).fetchone()
            if row is None:
                raise IntegrityError("A candidate chunk is missing")
            reclaim += row[0]
        # The encrypted catalog anchor changes with every write. A preview survives a reopen,
        # but an old confirmation cannot silently select a different set of snapshots.
        digest = hashlib.sha256(bytes.fromhex(anchor) + policy.model_dump_json().encode())
        digest.update(len(remove).to_bytes(8, "big"))
        for identifier in remove:
            digest.update(bytes.fromhex(identifier))
        digest.update(len(dead).to_bytes(8, "big"))
        for identifier in sorted(dead):
            digest.update(bytes.fromhex(identifier))
        digest.update(str(reclaim).encode())
        return Plan(
            generation=catalog.generation,
            policy=policy,
            keep=tuple(s.id for s in catalog.snapshots if s.id in keep),
            remove=remove,
            removable_chunks=len(dead),
            reclaim_bytes=reclaim,
            confirmation=digest.hexdigest(),
        ), dead

    def plan_prune(self, policy: Policy, *, cancel: Cancel = never) -> Plan:
        with self._session() as (catalog, current):
            return self._plan(catalog, current.anchor, policy, cancel)[0]

    def prune(
        self, policy: Policy, confirmation: str, notify: Observer = quiet, *, cancel: Cancel = never
    ) -> Plan:
        with self._session(write=True) as (catalog, current):
            plan, dead = self._plan(catalog, current.anchor, policy, cancel)
            if not hmac.compare_digest(plan.confirmation.encode(), confirmation.encode()):
                raise SourceChanged("Prune confirmation is stale or incorrect. Preview again.")
            if not plan.remove:
                return plan
            self._verify(catalog.snapshots, current.anchor, True, notify, cancel)
            keep = set(plan.keep)
            remaining = tuple(s for s in catalog.snapshots if s.id in keep)
            self.db.executemany(
                "DELETE FROM manifests WHERE id=?", ((bytes.fromhex(i),) for i in plan.remove)
            )
            self.db.executemany(
                "DELETE FROM chunks WHERE id=?", ((bytes.fromhex(i),) for i in dead)
            )
            write_catalog(self.db, self._keys, current.envelope, catalog, remaining)
            notify(Progress("prune", "", len(dead), len(dead)))
            check_cancel(cancel)
        return plan

    def compact(self) -> int:
        if self._read_only:
            raise VaultError("Repository is open read-only")
        self.verify()
        # VACUUM owns its own SQLite transaction and cannot run inside BEGIN IMMEDIATE.
        self.db.execute("VACUUM")
        return self.path.stat().st_size

    def replica(
        self, destination: Path, notify: Observer = quiet, *, cancel: Cancel = never
    ) -> Verified:
        """Copy one committed generation and authenticate the staged copy before publication."""
        target = new_path(destination)
        with tempfile.TemporaryDirectory(prefix=".vaulttrail-copy-", dir=target.parent) as folder:
            stage = Path(folder) / "copy"

            def report(_status: int, remaining: int, total: int) -> None:
                check_cancel(cancel)
                notify(Progress("copy", target.name, total - remaining, total))

            with self._session() as (_, current), closing(sqlite3.connect(stage)) as dest:
                stage.chmod(0o600)
                self.db.backup(dest, pages=128, progress=report)
            with closing(connect(stage, True)) as clone:
                if header(clone).anchor != current.anchor:
                    raise IntegrityError("Replica catalog does not match the source")
                replica = Repository(stage, clone, self._keys, current.envelope, True)
                verified = replica.verify(anchor=current.anchor, notify=notify, cancel=cancel)
            check_cancel(cancel)
            publish(stage, target)
            sync_directory(target.parent)
        return verified
