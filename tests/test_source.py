"""File identity checks must agree for a stable path and its open descriptor."""

import os

import pytest

from vaulttrail.errors import SourceChanged
from vaulttrail.source import Fingerprint


@pytest.mark.parametrize("filename", ["readings.bin", "task.cmd", "program.exe", "run.bat"])
def test_handle_and_path_agree_when_mtime_differs_from_creation_time(tmp_path, filename):
    path = tmp_path / filename
    path.touch()
    content = b"ordinary synthetic data" * 65536
    path.write_bytes(content)
    stamp = 1_704_067_200_123_400_000
    os.utime(path, ns=(stamp, stamp))
    expected = Fingerprint.of(path.lstat())
    with path.open("rb") as stream:
        expected.check(os.fstat(stream.fileno()), path)
        assert stream.read() == content
        expected.check(os.fstat(stream.fileno()), path)


def test_changed_mtime_of_same_size_data_aborts_backup(vault, source):
    file = source / "raw.bin"
    previous = file.stat()
    stamp = previous.st_mtime_ns - 10_000_000_000

    def update(progress):
        if (
            progress.operation == "backup"
            and progress.path == "raw.bin"
            and progress.processed == progress.total
        ):
            file.write_bytes(b"0" * previous.st_size)
            os.utime(file, ns=(stamp, stamp))

    with pytest.raises(SourceChanged):
        vault.snapshot(source, "changed in place", update)
    assert vault.verify().snapshots == 0


def test_new_inode_with_same_length_and_mtime_is_rejected(tmp_path):
    path = tmp_path / "before"
    other = tmp_path / "after"
    path.write_bytes(b"abcd")
    other.write_bytes(b"efgh")
    recorded = Fingerprint.of(path.lstat())
    os.utime(other, ns=(recorded.modified, recorded.modified))
    other.replace(path)
    with pytest.raises(SourceChanged):
        recorded.check(path.lstat(), path)
