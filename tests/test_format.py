import io
import random
from datetime import datetime, timezone

import pytest
from fastcdc import fastcdc
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from vaulttrail.crypto import MAX_CHUNK, Keys
from vaulttrail.errors import IntegrityError, UnsafePath, VaultError
from vaulttrail.models import Entry, Manifest, Policy, Snapshot, retained
from vaulttrail.paths import portable
from vaulttrail.source import AVG_CHUNK, MIN_CHUNK, chunks


@given(st.binary(min_size=1, max_size=15000))
@settings(max_examples=35)
def test_authenticated_round_trip_with_fresh_nonce(data):
    keys = Keys.generate()
    address = keys.identify(data)
    first = keys.encrypt_chunk(address, data)
    second = keys.encrypt_chunk(address, data)
    assert first != second
    assert keys.decrypt_chunk(address, first) == data
    assert keys.decrypt_chunk(address, second) == data
    assert Keys.generate().identify(data) != address


def test_a_record_is_bound_to_kind_repository_and_address():
    keys = Keys.generate()
    identifier = keys.identify(b"payload")
    box = keys.encrypt_chunk(identifier, b"payload")
    for error in (box[:-1], b"", bytes([box[0] ^ 1]) + box[1:]):
        with pytest.raises(IntegrityError):
            keys.decrypt_chunk(identifier, error)
    with pytest.raises(IntegrityError):
        keys.decrypt_chunk(keys.identify(b"other"), box)
    with pytest.raises(IntegrityError):
        Keys.generate().decrypt_chunk(identifier, box)
    with pytest.raises(IntegrityError):
        keys.decrypt_manifest(identifier, box)
    with pytest.raises(IntegrityError):
        keys.decrypt_chunk(identifier, keys.encrypt_chunk(identifier, b"other"))


@pytest.mark.parametrize(
    "size",
    [0, 1, MIN_CHUNK - 1, MIN_CHUNK, MAX_CHUNK - 1, MAX_CHUNK, MAX_CHUNK + 1, 5 * MAX_CHUNK + 375],
)
def test_streaming_matches_whole_buffer_at_arbitrary_boundaries(size):
    data = random.Random(294).randbytes(size)
    expected = (
        [
            data[c.offset : c.offset + c.length]
            for c in fastcdc(data, min_size=MIN_CHUNK, avg_size=AVG_CHUNK, max_size=MAX_CHUNK)
        ]
        if data
        else []
    )
    for width in (MAX_CHUNK, MAX_CHUNK + 33, 4 * MAX_CHUNK):
        actual = list(chunks(io.BytesIO(data), width))
        assert b"".join(actual) == data
        assert actual == expected


def test_streaming_large_identical_regions():
    data = bytes(3 * MAX_CHUNK + 7)
    assert b"".join(chunks(io.BytesIO(data))) == data
    with pytest.raises(ValueError):
        list(chunks(io.BytesIO(data), 5))


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/absolute",
        "a//b",
        "../file",
        "./temp",
        "d/../x",
        "dir/",
        "d\\x",
        "C:/old",
        "readme:extra",
        "folder/CON.txt",
        "COM¹.ini",
        "name.",
        "ends-in-space ",
        "nul",
        "a\x00b",
        "Lpt2",
        "x/" * 129 + "y",
        "long" * 64,
    ],
)
def test_portable_paths_reject_unsafe_or_ambiguous_names(path):
    with pytest.raises(UnsafePath):
        portable(path)


def test_manifest_requires_distinct_normalized_paths_and_parents():
    def directory(path):
        return Entry(path=path, kind="directory", mtime_ns=0)

    for names in [("old/item",), ("Report", "report"), ("é", "e\u0301"), ("a", "a")]:
        with pytest.raises(ValidationError):
            Manifest(id="0" * 32, entries=tuple(map(directory, names)))
    assert Manifest(id="0" * 32, entries=(directory("a"), directory("a/b")))


def test_retention_uses_distinct_calendar_buckets_pins_and_minimum_one():
    def snap(i, day, pinned=False):
        return Snapshot(
            id=f"{i:032x}",
            created=datetime.fromisoformat(day).replace(tzinfo=timezone.utc),
            label="demo",
            files=0,
            directories=0,
            logical_bytes=0,
            new_bytes=0,
            stored_bytes=0,
            chunks=0,
            new_chunks=0,
            manifest_digest="0" * 64,
            pinned=pinned,
        )

    snapshots = (
        snap(1, "2025-11-12", True),
        snap(2, "2025-12-26"),
        snap(3, "2025-12-27"),
        snap(4, "2025-12-29"),
        snap(5, "2026-01-01"),
        snap(6, "2026-01-01T15:22:00"),
    )
    chosen = retained(snapshots, Policy(last=1, weekly=2, daily=2))
    assert chosen == {snapshots[i].id for i in (0, 2, 3, 5)}
    with pytest.raises(ValidationError):
        Policy(last=0)


@pytest.mark.parametrize(
    "password", ["", "short", " " * 20, "x" * 1025, "x" * 14 + "\n", "sample\x00phrase"]
)
def test_rejects_invalid_passwords(password):
    with pytest.raises(VaultError):
        Keys.generate().wrap(password)
