"""Single-file storage. SQLite owns the writer lock and the rollback journal."""

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from .crypto import ENVELOPE, MAX_CATALOG, MAX_CHUNK, MAX_MANIFEST, Keys
from .errors import IntegrityError, Locked, UnsafePath, VaultError
from .models import Catalog, Manifest, Snapshot
from .paths import new_path, publish, regular, sync_directory

APPLICATION_ID = 0x5654524C
VERSION = 1
SCHEMA = Path(__file__).with_name("schema.sql")
OVERHEAD = 29  # 12-byte nonce, encoding tag, 16-byte authentication tag


def create_file(path: Path, password: str) -> Path:
    target = new_path(path)
    keys = Keys.generate()
    envelope = keys.wrap(password)
    box = keys.encrypt_catalog(Catalog().model_dump_json().encode(), envelope)
    with TemporaryDirectory(prefix=".vaulttrail-create-", dir=target.parent) as folder:
        stage = Path(folder) / "vault"
        with closing(sqlite3.connect(stage)) as db:
            os.chmod(stage, 0o600)
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA journal_mode=DELETE")
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            with db:
                db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                db.execute(f"PRAGMA user_version={VERSION}")
                db.execute(
                    "INSERT INTO header VALUES(1,?,?,?,?)",
                    (VERSION, keys.repository, envelope, box),
                )
        publish(stage, target)
        sync_directory(target.parent)
    return target


def connect(path: Path, read_only: bool) -> sqlite3.Connection:
    # SQLite derives the rollback journal name from the database pathname.
    if regular(path).st_nlink > 1:
        raise UnsafePath("Open a repository with a single filesystem name, not a hard link")
    mode = "ro" if read_only else "rw"
    db = sqlite3.connect(
        path.resolve(strict=True).as_uri() + "?mode=" + mode,
        uri=True,
        isolation_level=None,
        timeout=1.0,
    )
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA synchronous=FULL")
        if read_only:
            db.execute("PRAGMA query_only=ON")
        if (
            db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or db.execute("PRAGMA user_version").fetchone()[0] != VERSION
        ):
            raise IntegrityError("Unsupported repository format")
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def transaction(db: sqlite3.Connection, *, write: bool = False) -> Iterator[None]:
    if db.in_transaction:
        raise VaultError("Nested operations on one connection are not supported")
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield
        db.commit()
    except sqlite3.OperationalError as error:
        if "locked" in str(error).lower() or "busy" in str(error).lower():
            raise Locked("Repository is busy; retry after the current operation") from error
        raise
    finally:
        if db.in_transaction:
            db.rollback()


@dataclass(frozen=True)
class Header:
    repository: bytes
    envelope: bytes
    box: bytes

    @property
    def anchor(self) -> str:
        return hashlib.sha256(self.repository + self.envelope + self.box).hexdigest()


def header(db: sqlite3.Connection) -> Header:
    row = db.execute(
        """SELECT repository,envelope,catalog FROM header
                      WHERE singleton=1 AND version=? AND length(repository)=16
                      AND length(envelope)=? AND length(catalog)<=?""",
        (VERSION, ENVELOPE, MAX_CATALOG + OVERHEAD),
    ).fetchone()
    if row is None or not all(isinstance(item, bytes) for item in row):
        raise IntegrityError("Invalid repository header")
    return Header(*row)


def read_catalog(keys: Keys, current: Header) -> Catalog:
    raw = keys.decrypt_catalog(current.box, current.envelope)
    try:
        return Catalog.model_validate_json(raw)
    except ValidationError as error:
        raise IntegrityError("Invalid encrypted catalog") from error


def write_catalog(
    db: sqlite3.Connection,
    keys: Keys,
    envelope: bytes,
    previous: Catalog,
    snapshots: tuple[Snapshot, ...],
) -> None:
    current = Catalog(generation=previous.generation + 1, snapshots=snapshots)
    box = keys.encrypt_catalog(current.model_dump_json().encode(), envelope)
    updated = db.execute(
        "UPDATE header SET envelope=?,catalog=? WHERE singleton=1", (envelope, box)
    )
    if updated.rowcount != 1:
        raise IntegrityError("Repository header is missing")


def read_manifest(db: sqlite3.Connection, keys: Keys, snapshot: Snapshot) -> Manifest:
    identifier = bytes.fromhex(snapshot.id)
    row = db.execute(
        "SELECT payload FROM manifests WHERE id=? AND length(payload)<=?",
        (identifier, MAX_MANIFEST + OVERHEAD),
    ).fetchone()
    if row is None or not isinstance(row[0], bytes):
        raise IntegrityError("Missing or invalid manifest")
    raw = keys.decrypt_manifest(identifier, row[0])
    if hashlib.sha256(raw).hexdigest() != snapshot.manifest_digest:
        raise IntegrityError("Manifest digest disagrees with the encrypted catalog")
    try:
        manifest = Manifest.model_validate_json(raw)
    except ValidationError as error:
        raise IntegrityError("Invalid snapshot manifest") from error
    files = sum(e.kind == "file" for e in manifest.entries)
    if (
        manifest.id != snapshot.id
        or files != snapshot.files
        or len(manifest.entries) - files != snapshot.directories
        or sum(e.size for e in manifest.entries) != snapshot.logical_bytes
        or len({c for e in manifest.entries for c in e.chunks}) != snapshot.chunks
    ):
        raise IntegrityError("Manifest does not match its catalog entry")
    return manifest


def read_chunk(db: sqlite3.Connection, keys: Keys, identifier: str) -> bytes:
    key = bytes.fromhex(identifier)
    row = db.execute(
        "SELECT payload FROM chunks WHERE id=? AND length(payload)<=?", (key, MAX_CHUNK + OVERHEAD)
    ).fetchone()
    if row is None or not isinstance(row[0], bytes):
        raise IntegrityError(f"Missing or invalid chunk: {identifier[:12]}")
    return keys.decrypt_chunk(key, row[0])


class ChunkWriter:
    """Count each unique address once per snapshot. Authenticate reused bytes before commit."""

    def __init__(self, db: sqlite3.Connection, keys: Keys):
        self.db = db
        self.keys = keys
        self.seen: set[bytes] = set()
        self.new_bytes = self.stored_bytes = self.new_chunks = 0

    def save(self, raw: bytes) -> str:
        key = self.keys.identify(raw)
        if key in self.seen:
            return key.hex()
        existing = self.db.execute(
            "SELECT length(payload) FROM chunks WHERE id=?", (key,)
        ).fetchone()
        if existing is None:
            payload = self.keys.encrypt_chunk(key, raw)
            self.db.execute("INSERT INTO chunks VALUES(?,?)", (key, payload))
            size = len(payload)
            self.new_chunks += 1
            self.new_bytes += size
        else:
            if read_chunk(self.db, self.keys, key.hex()) != raw:
                raise IntegrityError("Stored bytes differ from the source")
            size = existing[0]
        self.stored_bytes += size
        self.seen.add(key)
        return key.hex()
