"""Scan a quiescent local directory, detecting common changes during a read."""

import hashlib
import os
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .crypto import MAX_CHUNK
from .errors import SourceChanged, UnsafePath, VaultError
from .models import Entry
from .paths import folded, is_link, portable, regular

# FastCDC 1.7 prints a notice on import when it falls back to Python. Keep CLI stdout JSON.
with redirect_stdout(sys.stderr):
    from fastcdc import fastcdc

MIN_CHUNK = 64 * 1024
AVG_CHUNK = 256 * 1024
READ_SIZE = 4 * MAX_CHUNK


@dataclass(frozen=True)
class Progress:
    operation: str
    path: str
    processed: int
    total: int


Observer = Callable[[Progress], None]


def quiet(_progress: Progress) -> None:
    pass


def chunks(stream: BinaryIO, read_size: int = READ_SIZE) -> Iterator[bytes]:
    """Keep at most one uncertain suffix across reads, preserving FastCDC boundaries."""
    if read_size < MAX_CHUNK:
        raise ValueError("The read buffer must hold one maximum-size chunk")
    pending = b""
    while True:
        incoming = stream.read(read_size)
        data = pending + incoming
        if not data:
            break
        offset = 0
        for block in fastcdc(data, min_size=MIN_CHUNK, avg_size=AVG_CHUNK, max_size=MAX_CHUNK):
            if incoming and len(data) - offset < MAX_CHUNK:
                break
            if block.offset != offset or not 0 < block.length <= MAX_CHUNK:
                raise VaultError("Invalid boundary from FastCDC")
            end = offset + block.length
            yield data[offset:end]
            offset = end
        pending = data[offset:]
        if not incoming:
            if pending:
                raise VaultError("Unconsumed file data")
            break


@dataclass(frozen=True)
class Fingerprint:
    device: int
    inode: int
    mode: int
    size: int
    modified: int
    change_or_birth: int

    @classmethod
    def of(cls, info: os.stat_result) -> "Fingerprint":
        mode = info.st_mode
        stamp = info.st_ctime_ns
        if os.name == "nt":
            # On Windows CPython 3.12 can report creation time for lstat().st_ctime
            # and change time for fstat().st_ctime. Both report the same birth time.
            stamp = getattr(info, "st_birthtime_ns", stamp)
            if stat.S_ISREG(mode):
                # Only a pathname can give Python the .exe/.cmd suffix hint.
                mode &= ~0o111
        return cls(info.st_dev, info.st_ino, mode, info.st_size, info.st_mtime_ns, stamp)

    def check(self, info: os.stat_result, path: Path) -> None:
        if self != Fingerprint.of(info):
            raise SourceChanged(f"Source changed: {path}")


def scan(root: Path, vault: Path, notify: Observer) -> dict[str, Fingerprint]:
    regular(root, directory=True)
    if vault.is_relative_to(root):
        raise UnsafePath("The repository must be outside the source directory")
    vault_stat = regular(vault)
    seen: set[str] = set()
    files: dict[str, Fingerprint] = {}

    def walk(folder: Path) -> None:
        for path in sorted(folder.iterdir(), key=lambda item: item.name):
            rel = portable(path.relative_to(root).as_posix())
            key = folded(rel)
            if key in seen:
                raise UnsafePath(f"Case or Unicode collision: {rel}")
            seen.add(key)
            info = path.lstat()
            if is_link(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise UnsafePath(f"Links and special files cannot be backed up: {rel}")
            if os.path.samestat(vault_stat, info):
                raise UnsafePath("Source contains a hard link to the repository")
            files[rel] = Fingerprint.of(info)
            notify(Progress("scan", rel, len(files), 0))
            if stat.S_ISDIR(info.st_mode):
                walk(path)

    walk(root)
    return files


def capture(
    root: Path, vault: Path, save: Callable[[bytes], str], notify: Observer
) -> tuple[Entry, ...]:
    regular(root, directory=True)
    root = root.resolve(strict=True)
    before = scan(root, vault, notify)
    total = sum(f.size for f in before.values() if stat.S_ISREG(f.mode))
    processed = 0
    entries = []
    for rel, expected in before.items():
        if stat.S_ISDIR(expected.mode):
            entries.append(Entry(path=rel, kind="directory", mtime_ns=expected.modified))
            continue
        path = root / rel
        expected.check(regular(path), path)
        if not path.resolve(strict=True).is_relative_to(root):
            raise UnsafePath("A source file resolved outside the root")
        identifiers = []
        hasher = hashlib.sha256()
        size = 0
        notify(Progress("backup", rel, processed, total))
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            expected.check(opened, path)
            for block in chunks(stream):
                identifiers.append(save(block))
                hasher.update(block)
                processed += len(block)
                size += len(block)
                notify(Progress("backup", rel, processed, total))
            finished = os.fstat(stream.fileno())
            expected.check(finished, path)
            # Compare change times from like-for-like handle queries as well.
            if opened.st_ctime_ns != finished.st_ctime_ns:
                raise SourceChanged(f"File metadata changed during read: {rel}")
        if size != expected.size:
            raise SourceChanged(f"File length changed: {rel}")
        entries.append(
            Entry(
                path=rel,
                kind="file",
                size=size,
                executable=bool(expected.mode & 0o100),
                mtime_ns=expected.modified,
                sha256=hasher.hexdigest(),
                chunks=tuple(identifiers),
            )
        )
    if before != scan(root, vault, notify):
        raise SourceChanged("Directory changed during backup; retry with a quiet source")
    return tuple(entries)
