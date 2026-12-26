import os
from pathlib import Path

import pytest

from vaulttrail.store import Repository

PHRASE = "temporary synthetic phrase"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    (root / "notes").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "notes" / "данные.csv").write_bytes(b"city,temperature\nOslo,3\n")
    (root / "zero").touch()
    (root / "raw.bin").write_bytes(bytes(range(256)) * 1800)
    return root


@pytest.fixture
def vault(tmp_path: Path):
    with Repository.create(tmp_path / "sample.vault", PHRASE) as repo:
        yield repo
