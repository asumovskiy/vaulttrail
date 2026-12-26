import argparse
import getpass
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .demo import DEMO_FILE, DEMO_PASSWORD, populate
from .errors import Cancelled, IntegrityError, Locked, UnlockError, VaultError
from .models import Policy
from .store import Repository


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="vaulttrail", description="Encrypted local snapshots. Results are JSON."
    )
    root.add_argument(
        "--password-stdin",
        action="store_true",
        help="read one UTF-8 line instead of prompting; passwd reads two",
    )
    commands = root.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="create a synthetic dataset in a new directory")
    demo.add_argument("directory", type=Path)

    def command(name: str, description: str) -> argparse.ArgumentParser:
        op = commands.add_parser(name, help=description)
        op.add_argument("vault", type=Path)
        return op

    command("init", "create a new repository")
    command("list", "show storage statistics, catalog anchor and snapshots, oldest first")
    backup = command("backup", "capture a directory")
    backup.add_argument("source", type=Path)
    backup.add_argument("--label", required=True)
    listing = command("files", "show the authenticated file manifest")
    listing.add_argument("snapshot", nargs="?", default="latest")
    restore = command("restore", "restore to a new directory; never overwrite existing data")
    restore.add_argument("snapshot")
    restore.add_argument("destination", type=Path)
    restore.add_argument(
        "--only", help="restore a relative file or subtree, preserving its parent directories"
    )
    verify = command("verify", "read and authenticate every referenced file")
    verify.add_argument("snapshot", nargs="?", help="omit for a full consistency check")
    verify.add_argument("--anchor", help="require an exact catalog fingerprint")
    diff = command("diff", "compare two versions of a tree")
    diff.add_argument("left")
    diff.add_argument("right")
    for op in ("pin", "unpin"):
        command(op, "change retention protection for one snapshot").add_argument("snapshot")
    prune = command("prune", "preview retention; supply the returned digest to commit")
    prune.add_argument("--last", type=int, default=3)
    prune.add_argument("--daily", type=int, default=0)
    prune.add_argument("--weekly", type=int, default=0)
    prune.add_argument("--confirm", metavar="DIGEST")
    command("passwd", "rewrap the repository key with a new passphrase")
    command("compact", "verify then reclaim free SQLite pages")
    copy = command("replica", "publish an independently verified copy to a new file")
    copy.add_argument("destination", type=Path)
    return root


def password(stdin: bool, new: bool = False) -> str:
    if stdin:
        raw = sys.stdin.buffer.readline(4099)
        if not raw or len(raw) > 4098:
            raise VaultError("Expected one UTF-8 passphrase line")
        return raw.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8")
    if not sys.stdin.isatty():
        raise VaultError("No interactive terminal. Use --password-stdin for piped input.")
    value = getpass.getpass("New passphrase: " if new else "Passphrase: ")
    if new and value != getpass.getpass("Repeat passphrase: "):
        raise VaultError("Passphrases differ")
    return value


def run(args: argparse.Namespace) -> dict[str, Any]:
    op = args.command
    if op == "demo":
        summary = populate(args.directory)
        return {
            "vault": str(args.directory / DEMO_FILE),
            "demo_passphrase": DEMO_PASSWORD,
            "summary": summary.model_dump(mode="json"),
        }
    secret = password(args.password_stdin, op == "init")
    if op == "init":
        with Repository.create(args.vault, secret) as repo:
            return repo.summary().model_dump(mode="json")
    with Repository.open(args.vault, secret) as repo:
        if op == "list":
            return repo.summary().model_dump(mode="json")
        if op == "backup":
            return repo.snapshot(args.source, args.label).model_dump(mode="json")
        if op == "files":
            return repo.manifest(args.snapshot).model_dump(mode="json")
        if op == "restore":
            return repo.restore(args.snapshot, args.destination, subtree=args.only).model_dump(
                mode="json"
            )
        if op == "verify":
            return repo.verify(args.snapshot, anchor=args.anchor).model_dump(mode="json")
        if op == "diff":
            return {"changes": [item.model_dump() for item in repo.compare(args.left, args.right)]}
        if op in ("pin", "unpin"):
            return repo.pin(args.snapshot, op == "pin").model_dump(mode="json")
        if op == "prune":
            policy = Policy(last=args.last, daily=args.daily, weekly=args.weekly)
            if args.confirm is None:
                return {"applied": False, **repo.plan_prune(policy).model_dump(mode="json")}
            return {"applied": True, **repo.prune(policy, args.confirm).model_dump(mode="json")}
        if op == "compact":
            return {"file_bytes": repo.compact()}
        if op == "replica":
            return repo.replica(args.destination).model_dump(mode="json")
        if op == "passwd":
            repo.change_password(password(args.password_stdin, new=True))
            return {"changed": True, "anchor": repo.summary().anchor}
        raise AssertionError(op)


def main() -> int:
    args = parser().parse_args()
    try:
        result = run(args)
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except (KeyboardInterrupt, Cancelled):
        print("Operation interrupted", file=sys.stderr)
        return 130
    except (VaultError, sqlite3.Error, OSError, ValidationError, UnicodeError, EOFError) as error:
        print(f"vaulttrail: {error}", file=sys.stderr)
        if isinstance(error, UnlockError):
            return 3
        if isinstance(error, IntegrityError):
            return 4
        if isinstance(error, Locked):
            return 5
        return 1
