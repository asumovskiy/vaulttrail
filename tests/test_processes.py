"""Crash injection uses os._exit to skip Python cleanup and finally blocks."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import PHRASE

from vaulttrail.models import Policy
from vaulttrail.store import Repository

ENV = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))


def cli(*args, phrase=PHRASE, code=0):
    process = subprocess.run(
        [sys.executable, "-m", "vaulttrail", "--password-stdin", *args],
        env=ENV,
        input=(phrase + "\n").encode(),
        capture_output=True,
        timeout=30,
    )
    assert process.returncode == code, process.stderr.decode(errors="replace")
    assert PHRASE.encode() not in process.stdout + process.stderr
    if code:
        assert not process.stdout
        return process.stderr.decode(errors="replace")
    return json.loads(process.stdout)


def test_cli_roundtrip_from_another_process(source, tmp_path):
    root = tmp_path / "sample.vault"
    assert cli("init", root)["generation"] == 0
    first = cli("backup", root, source, "--label", "first")
    (source / "extra").write_bytes(b"new text")
    second = cli("backup", root, source, "--label", "second")
    assert cli("list", root)["generation"] == 2
    assert cli("files", root)["id"] == second["id"]
    assert cli("diff", root, first["id"], "latest")["changes"][0]["path"] == "extra"
    assert cli("verify", root)["files"] == 7
    assert cli("restore", root, "latest", tmp_path / "out", "--only", "extra")["files"] == 1
    assert (tmp_path / "out" / "extra").read_bytes() == b"new text"
    assert cli("pin", root, first["id"])["pinned"]
    assert not cli("unpin", root, first["id"])["pinned"]
    preview = cli("prune", root, "--last", "1")
    assert not preview["applied"] and preview["remove"] == [first["id"]]
    assert cli("prune", root, "--last", "1", "--confirm", preview["confirmation"])["applied"]
    assert cli("compact", root)["file_bytes"] > 0
    assert cli("replica", root, tmp_path / "copy.vault")["files"] == 4
    new_phrase = "separate synthetic password"
    assert cli("passwd", root, phrase=PHRASE + "\n" + new_phrase)["changed"]
    assert "Wrong passphrase" in cli("verify", root, code=3)
    assert cli("verify", root, phrase=new_phrase)["files"] == 4
    assert "anchor" in cli("verify", root, "--anchor", "0" * 64, phrase=new_phrase, code=4)


def test_interrupted_write_is_rolled_back_on_next_open(vault, source):
    baseline = vault.snapshot(source, "baseline")
    anchor = vault.summary().anchor
    path = vault.path
    vault.close()
    (source / "large").write_bytes(os.urandom(5 * 1024 * 1024))
    program = """
import os,sys
from pathlib import Path
from vaulttrail.store import Repository
def kill(progress):
    if progress.operation=='commit':
        os._exit(73)
with Repository.open(Path(sys.argv[1]),sys.stdin.readline().strip()) as v:
    v.snapshot(Path(sys.argv[2]),'interrupted',kill)
"""
    result = subprocess.run(
        [sys.executable, "-c", program, path, source], input=PHRASE.encode(), env=ENV, timeout=30
    )
    assert result.returncode == 73
    with Repository.open(path, PHRASE) as recovered:
        assert recovered.verify(anchor=anchor).snapshots == 1
        assert recovered.summary().snapshots == (baseline,)
        assert recovered.snapshot(source, "retry").new_bytes > 0
        assert recovered.verify().snapshots == 2


def test_another_process_sees_only_committed_state_and_cannot_start_a_second_writer(vault, source):
    first = vault.snapshot(source, "before")
    observed = []

    def observer(progress):
        if progress.operation == "commit":
            observed.append(cli("list", vault.path)["snapshots"])
            assert "busy" in cli("backup", vault.path, source, "--label", "concurrent", code=5)

    vault.snapshot(source, "next", observer)
    assert observed == [[first.model_dump(mode="json")]]
    assert vault.verify().snapshots == 2


def test_exception_after_delete_preserves_all_versions(vault, source):
    vault.snapshot(source, "first")
    (source / "raw.bin").write_bytes(b"different")
    vault.snapshot(source, "second")
    plan = vault.plan_prune(Policy(last=1))
    before = vault.summary()

    def stop(progress):
        if progress.operation == "prune":
            raise RuntimeError("worker stopped")

    with pytest.raises(RuntimeError, match="worker stopped"):
        vault.prune(plan.policy, plan.confirmation, stop)
    assert vault.summary() == before
    assert vault.verify().snapshots == 2
