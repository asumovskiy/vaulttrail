"""Reproducible, fictional engineering data for the desktop tour and CLI walkthrough."""

import random
from pathlib import Path

from .models import Summary
from .source import Observer, quiet
from .store import Repository

DEMO_PASSWORD = "demo only - synthetic files"
DEMO_FILE = "Field-notes.vault"


def populate(parent: Path, notify: Observer = quiet) -> Summary:
    parent.mkdir(parents=True, exist_ok=False)
    root = parent / "Field-notes"
    logs = root / "measurements"
    notes = root / "reports"
    logs.mkdir(parents=True)
    notes.mkdir()
    (root / "calibration").mkdir()
    original = random.Random(87321).randbytes(8 * 1024 * 1024)
    sensor = logs / "station-04.bin"
    sensor.write_bytes(original)
    (logs / "station-05.bin").write_bytes(random.Random(9902).randbytes(4 * 1024 * 1024))
    (notes / "readme.txt").write_text(
        "Synthetic weather station readings. All values are simulated.\n", encoding="utf-8"
    )
    (root / "sensors.csv").write_text("station,unit\n04,hPa\n05,mm\n", encoding="utf-8")
    draft = notes / "draft.txt"
    draft.write_bytes(b"Preliminary values\n")
    with Repository.create(parent / DEMO_FILE, DEMO_PASSWORD) as repo:
        first = repo.snapshot(root, "Исходные измерения", notify)
        repo.pin(first.id)
        sensor.write_bytes(b"weather:v2\n" + original)
        (notes / "overview.md").write_bytes(b"# Station 04\n\nMetadata updated.\n")
        repo.snapshot(root, "Заголовки и описание", notify)
        draft.unlink()
        (logs / "reference.bin").write_bytes(original)
        (notes / "overview.md").write_bytes(b"# Station 04\n\nComparison to baseline complete.\n")
        repo.snapshot(root, "Сверка с эталоном", notify)
        (logs / "station-06.bin").write_bytes(random.Random(993).randbytes(2 * 1024 * 1024))
        (root / "sensors.csv").write_bytes(b"station,unit\n04,hPa\n05,mm\n06,C\n")
        repo.snapshot(root, "Данные новой станции", notify)
        repo.verify(notify=notify)
        return repo.summary()
