"""Use the same file verification path for a restore and for a dry integrity check."""

import hashlib
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

from .crypto import Keys
from .database import read_chunk
from .errors import IntegrityError, UnsafePath
from .models import Entry, Manifest, Restored
from .paths import new_path, portable, publish, regular, sync_directory
from .source import Observer, Progress


def verified_blocks(db: sqlite3.Connection, keys: Keys, entry: Entry) -> Iterator[bytes]:
    digest = hashlib.sha256()
    size = 0
    for identifier in entry.chunks:
        raw = read_chunk(db, keys, identifier)
        size += len(raw)
        if size > entry.size:
            raise IntegrityError(f"File exceeds its declared length: {entry.path}")
        digest.update(raw)
        yield raw
    if size != entry.size or digest.hexdigest() != entry.sha256:
        raise IntegrityError(f"File digest mismatch: {entry.path}")


def select_entries(manifest: Manifest, subtree: str | None) -> tuple[Entry, ...]:
    if subtree is None:
        return manifest.entries
    portable(subtree)
    if not any(entry.path == subtree for entry in manifest.entries):
        raise UnsafePath("Requested path is absent from the snapshot")
    return tuple(
        e
        for e in manifest.entries
        if e.path == subtree or e.path.startswith(subtree + "/") or subtree.startswith(e.path + "/")
    )


def _check_staged_files(
    stage: Path, entries: tuple[Entry, ...], total: int, notify: Observer, check: Callable[[], None]
) -> None:
    """Read back the staged tree, including empty files, before exposing the destination."""
    checked = 0
    for entry in entries:
        check()
        path = stage.joinpath(*entry.path.split("/"))
        info = regular(path, directory=entry.kind == "directory")
        if entry.kind == "directory":
            continue
        if info.st_size != entry.size:
            raise IntegrityError(f"Staged file length mismatch: {entry.path}")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while data := stream.read(1024 * 1024):
                check()
                digest.update(data)
                checked += len(data)
                notify(Progress("readback", entry.path, checked, total))
        if digest.hexdigest() != entry.sha256:
            raise IntegrityError(f"Staged file digest mismatch: {entry.path}")
        os.utime(path, ns=(entry.mtime_ns, entry.mtime_ns))


def restore_tree(
    db: sqlite3.Connection,
    keys: Keys,
    manifest: Manifest,
    destination: Path,
    subtree: str | None,
    notify: Observer,
    check: Callable[[], None],
) -> Restored:
    target = new_path(destination)
    entries = select_entries(manifest, subtree)
    total = sum(e.size for e in entries)
    directories: list[tuple[Path, int]] = []
    completed = 0
    stage = Path(tempfile.mkdtemp(prefix=".vaulttrail-restore-", dir=target.parent))
    published = False
    try:
        for entry in entries:
            check()
            path = stage.joinpath(*entry.path.split("/"))
            regular(path.parent, directory=True)
            if not path.parent.resolve(strict=True).is_relative_to(stage):
                raise UnsafePath("Restore target escapes the staging directory")
            if entry.kind == "directory":
                path.mkdir(mode=0o700)
                directories.append((path, entry.mtime_ns))
                continue
            notify(Progress("restore", entry.path, completed, total))
            with path.open("xb") as stream:
                for raw in verified_blocks(db, keys, entry):
                    check()
                    if stream.write(raw) != len(raw):
                        raise OSError("Incomplete file write")
                    completed += len(raw)
                    notify(Progress("restore", entry.path, completed, total))
                stream.flush()
                if os.name != "nt":
                    path.chmod(0o700 if entry.executable else 0o600)
                os.fsync(stream.fileno())
        _check_staged_files(stage, entries, total, notify, check)
        # Children change directory mtimes. Set them from the leaves up after all file writes.
        for folder, stamp in reversed(directories):
            os.utime(folder, ns=(stamp, stamp))
            sync_directory(folder)
        sync_directory(stage)
        check()
        publish(stage, target)
        published = True
        sync_directory(target.parent)
    finally:
        if not published:
            shutil.rmtree(stage)
    return Restored(
        id=manifest.id,
        destination=str(target),
        files=len(entries) - len(directories),
        directories=len(directories),
        bytes_written=completed,
    )
