"""Exchange a small synthetic vault between CI runners using the installed wheel."""

import argparse
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from vaulttrail.models import Policy
from vaulttrail.store import Repository

PHRASE = "public CI fixture — météo 07"
FIXTURE = "transfer.vault"
SERIES = hashlib.shake_256(b"generated station readings").digest(2 * 1024 * 1024)
NOTE = "Данные вымышлены.\n".encode() * 5000


def export(parent: Path) -> None:
    parent.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as folder:
        source = Path(folder)
        (source / "empty").mkdir()
        (source / "notes").mkdir()
        (source / "notes/отчёт.txt").write_bytes(NOTE)
        (source / "notes/zero").touch()
        (source / "series.bin").write_bytes(SERIES)
        with Repository.create(parent / FIXTURE, PHRASE) as repo:
            first = repo.snapshot(source, "Станция № 7")
            (source / "series.bin").write_bytes(b"v2\n" + SERIES)
            second = repo.snapshot(source, "Version 2")
            assert second.new_chunks < first.new_chunks
            anchor = repo.verify().anchor
        (parent / "anchor.txt").write_text(anchor, encoding="ascii")


def recover(parent: Path) -> None:
    anchor = (parent / "anchor.txt").read_text(encoding="ascii")
    with TemporaryDirectory() as folder, Repository.open(parent / FIXTURE, PHRASE) as repo:
        root = Path(folder)
        assert repo.verify(anchor=anchor).snapshots == 2
        first, second = repo.summary().snapshots
        assert first.label == "Станция № 7"
        assert [d.path for d in repo.compare(first.id, second.id)] == ["series.bin"]
        for snap, expected in ((first, SERIES), (second, b"v2\n" + SERIES)):
            dest = root / snap.id
            repo.restore(snap.id, dest)
            assert (dest / "series.bin").read_bytes() == expected
            assert (dest / "notes/отчёт.txt").read_bytes() == NOTE
            assert (dest / "notes/zero").read_bytes() == b""
            assert (dest / "empty").is_dir()
        repeated = repo.snapshot(root / second.id, "Reimport after restore")
        assert repeated.new_chunks == 0
        plan = repo.plan_prune(Policy(last=1))
        repo.prune(plan.policy, plan.confirmation)
        assert repo.verify().files == 3
        print("Verified both snapshots, restored 6 files, reused all chunks on reimport.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "recover"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.action == "export":
        export(args.directory)
    else:
        recover(args.directory)
