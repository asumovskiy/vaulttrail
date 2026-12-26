from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .paths import folded, portable

Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Label = Annotated[
    str,
    StringConstraints(
        min_length=1, max_length=96, pattern=r"^[^\x00-\x1f]+$", strip_whitespace=True
    ),
]
Count = Annotated[int, Field(ge=0, strict=True)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Entry(Record):
    path: str
    kind: Literal["directory", "file"]
    mtime_ns: int
    executable: bool = False
    size: Count = 0
    sha256: Digest | None = None
    chunks: tuple[Digest, ...] = ()

    @model_validator(mode="after")
    def validate_entry(self) -> "Entry":
        portable(self.path)
        if self.kind == "directory":
            if self.chunks or self.size or self.sha256 or self.executable:
                raise ValueError("A directory cannot contain file data")
        elif self.sha256 is None or bool(self.size) != bool(self.chunks):
            raise ValueError("Inconsistent file metadata")
        return self


class Manifest(Record):
    id: Id
    entries: tuple[Entry, ...]

    @model_validator(mode="after")
    def unique_paths(self) -> "Manifest":
        seen: set[str] = set()
        directories = {""}
        for entry in self.entries:
            key = folded(entry.path)
            if key in seen:
                raise ValueError("Duplicate or non-portable filenames")
            seen.add(key)
            if entry.path.rpartition("/")[0] not in directories:
                raise ValueError("Parent directory missing or listed out of order")
            if entry.kind == "directory":
                directories.add(entry.path)
        return self


class Snapshot(Record):
    id: Id
    label: Label
    created: AwareDatetime
    files: Count
    directories: Count
    logical_bytes: Count
    new_bytes: Count
    stored_bytes: Count
    chunks: Count
    new_chunks: Count
    manifest_digest: Digest
    pinned: bool = False


class Catalog(Record):
    generation: Count = 0
    snapshots: tuple[Snapshot, ...] = ()

    @model_validator(mode="after")
    def ordered(self) -> "Catalog":
        if len({s.id for s in self.snapshots}) != len(self.snapshots):
            raise ValueError("Duplicate snapshot ID")
        if any(
            a.created > b.created for a, b in zip(self.snapshots, self.snapshots[1:], strict=False)
        ):
            raise ValueError("Snapshots out of order")
        return self


class Summary(Record):
    repository: Id
    generation: Count
    snapshots: tuple[Snapshot, ...]
    unique_chunks: Count
    stored_bytes: Count
    logical_bytes: Count
    file_bytes: Count
    anchor: Digest


class Verified(Record):
    snapshots: Count
    files: Count
    bytes_read: Count
    chunks: Count
    anchor: Digest


class Restored(Record):
    id: Id
    destination: str
    files: Count
    directories: Count
    bytes_written: Count


class Difference(Record):
    path: str
    kind: Literal["directory", "file"]
    change: Literal["added", "removed", "modified", "metadata"]
    before: Count | None
    after: Count | None


class Policy(Record):
    last: int = Field(ge=1, le=100000, default=3)
    daily: int = Field(ge=0, le=3650, default=0)
    weekly: int = Field(ge=0, le=520, default=0)


class Plan(Record):
    generation: Count
    policy: Policy
    keep: tuple[Id, ...]
    remove: tuple[Id, ...]
    removable_chunks: Count
    reclaim_bytes: Count
    confirmation: Digest


def retained(snapshots: tuple[Snapshot, ...], policy: Policy) -> set[str]:
    """Buckets are distinct UTC days and ISO weeks with backups, including the latest."""
    keep = {s.id for s in snapshots[-policy.last :]}
    days: set[str] = set()
    weeks: set[tuple[int, int]] = set()
    for snapshot in reversed(snapshots):
        stamp: datetime = snapshot.created.astimezone(timezone.utc)
        day = stamp.date().isoformat()
        week = stamp.isocalendar()[:2]
        if snapshot.pinned:
            keep.add(snapshot.id)
        if len(days) < policy.daily and day not in days:
            keep.add(snapshot.id)
            days.add(day)
        if len(weeks) < policy.weekly and week not in weeks:
            keep.add(snapshot.id)
            weeks.add(week)
    return keep


def differences(left: Manifest, right: Manifest) -> list[Difference]:
    before = {e.path: e for e in left.entries}
    after = {e.path: e for e in right.entries}
    result = []
    for path in sorted(set(before) | set(after)):
        a, b = before.get(path), after.get(path)
        change: Literal["added", "removed", "modified", "metadata"]
        if a is None:
            change = "added"
        elif b is None:
            change = "removed"
        elif a.kind != b.kind or a.sha256 != b.sha256:
            change = "modified"
        elif a.executable != b.executable or a.mtime_ns != b.mtime_ns:
            change = "metadata"
        else:
            continue
        entry = b if b is not None else a
        assert entry is not None
        result.append(
            Difference(
                path=path,
                kind=entry.kind,
                change=change,
                before=a.size if a else None,
                after=b.size if b else None,
            )
        )
    return result
