# VaultTrail

[![Tests and recovery checks](https://github.com/asumovskiy/vaulttrail/actions/workflows/tests.yml/badge.svg)](https://github.com/asumovskiy/vaulttrail/actions/workflows/tests.yml)

VaultTrail keeps encrypted versions of a local directory in a single SQLite file. Save a folder, change a few files and take another snapshot. You can compare the versions, recover one file or restore the entire tree. VaultTrail reads the restored files back and checks their SHA-256 digests before the destination becomes visible.

The Python CLI and the PySide6 desktop app share one storage engine. The desktop interface is in Russian. The CLI prints JSON, and its help and documentation are in English. All examples use synthetic data.

![VaultTrail desktop showing the contents of a weather station archive, four versions and storage statistics](docs/desktop.png)

## Try it locally

Use 64-bit CPython 3.10–3.12 on Windows or Linux. Python 3.12 is a good starting point. From the repository root, create and activate a virtual environment:

```sh
python -m venv .venv
# PowerShell: .venv\Scripts\Activate.ps1
# Linux:      source .venv/bin/activate
python -m pip install -e ".[desktop]"
python -m vaulttrail.desktop --demo
```

The demo builds four snapshots of a fictional weather station archive in a new directory under the application's local data folder. It uses a **public demo passphrase**. Close the demo via the **⋯** menu and create a separate vault before working with personal files.

1. Click **Изменения** (changes). Choose the oldest snapshot as the comparison point to see the new station, a modified binary file and the deleted draft.
2. Select the oldest snapshot, open **Файлы** (files), search for `draft.txt` and click **Восстановить выбранное…** (restore selection). Choose a new destination folder. The recovered file keeps its `reports/` parent.
3. Click **Новый снимок** (new snapshot) and accept the default. All file content already exists, so the new snapshot adds zero encrypted chunks.
4. Click **Проверить** (verify) to authenticate all versions. The **⋯** menu also offers a verified replica and a retention preview.

![Changes since the first snapshot, with a selectable comparison point](docs/changes.png)

### What gets reused?

In one run of the supplied example, the four trees totaled **66.0 MiB**. Their encrypted chunks occupied **14.4 MiB** and the SQLite file occupied **14.5 MiB**. The sample deliberately reuses measurement data; results depend on the files.

| Version | Change in the synthetic archive | New chunk payloads |
| --- | --- | ---: |
| 1 | Record two stations and several small files | 12,584,415 bytes |
| 2 | Prepend an 11-byte header to an 8 MiB binary and add a report | 375,666 bytes |
| 3 | Save another copy of the original binary, remove a draft, revise the report | 76 bytes |
| 4 | Add a 2 MiB station and update the index | 2,097,444 bytes |

`stored_bytes` in `list` measures unique, compressed and encrypted chunk payloads. `file_bytes` includes SQLite structures, manifests, the catalog and reusable pages. `new_bytes` is historical: it measures what that particular snapshot inserted at creation time. Small, unique files can cost more to store than their original size.

## CLI walkthrough

For CLI-only use, install with `python -m pip install -e .`. These commands create a new `lab` directory and work without a server:

```sh
vaulttrail demo lab
vaulttrail list lab/Field-notes.vault
vaulttrail files lab/Field-notes.vault latest
vaulttrail verify lab/Field-notes.vault
vaulttrail restore lab/Field-notes.vault latest recovered --only reports/overview.md
vaulttrail replica lab/Field-notes.vault second.vault
```

The command `demo` prints the passphrase `demo only - synthetic files`. Use `latest`, a full snapshot ID or an unambiguous prefix of at least eight characters. The list runs from oldest to newest. To compare two versions, run `vaulttrail diff VAULT LEFT_ID RIGHT_ID`.

### Back up your own directory

Choose a local folder with no active writers. Put the vault outside the source and use a strong, unique passphrase. Losing it makes recovery impossible. For example, with an existing `notes` directory:

```sh
vaulttrail init notes.vault
vaulttrail backup notes.vault notes --label "Before editing"
vaulttrail pin notes.vault latest
# Edit the contents of notes, then close the editor.
vaulttrail backup notes.vault notes --label "Reviewed"
vaulttrail verify notes.vault
vaulttrail restore notes.vault latest restored-notes
```

`init`, `restore` and `replica` require a new destination under an existing parent. They refuse to overwrite even an empty directory. Use `vaulttrail passwd notes.vault` to change the passphrase. This rewraps the existing key; older copies still accept their old passphrases.

For automation, put `--password-stdin` **before** the subcommand and pipe a single UTF-8 line from a secret manager. `passwd` reads two lines, current then new. Keep secrets out of command arguments and shell history. JSON outputs can contain private file names and digests. Errors go to stderr. Exit codes: `0` success, `1` general error, `2` argument error, `3` unlock failed, `4` integrity failure, `5` busy, `130` interrupted.

## Recovery and retention

- `verify VAULT` checks SQLite structure, authenticates the catalog and manifests, reconstructs every file digest and checks for unreferenced objects. `verify VAULT ID` limits file verification to one snapshot.
- Keep the full `anchor` from a trusted verification separately. `verify VAULT --anchor HEX` requires an exact catalog match. A successful catalog update changes the anchor. An old, intact copy can pass verification without an external anchor.
- `replica VAULT NEW_FILE` uses SQLite's online backup API and verifies the staged copy against the captured anchor before publishing it. Store a copy on another device and test a restore.
- `pin VAULT ID` protects a version from retention. `unpin` removes that protection. Retention keeps the union of the most recent snapshots, the latest snapshot on each of the most recent occupied UTC days and ISO weeks, and all pinned versions.

```sh
vaulttrail prune notes.vault --last 3 --daily 7 --weekly 4
```

The command returns a preview with `keep`, `remove`, `reclaim_bytes` and a `confirmation` digest. Inspect the IDs. To apply it, repeat the same command with `--confirm DIGEST`. VaultTrail recomputes the plan inside a write transaction and verifies the repository before deleting anything. Changes to the catalog invalidate pending confirmations. SQLite can reuse freed pages. `vaulttrail compact notes.vault` performs a full verification followed by `VACUUM` to shrink the file; allow extra temporary disk space.

## Engineering notes

| Component | Responsibility |
| --- | --- |
| [Source scanner](src/vaulttrail/source.py) | Two tree scans, per-file checks and streaming FastCDC with stable boundaries across reads |
| [Record format](src/vaulttrail/crypto.py) | Argon2id, separate HKDF keys, keyed content identifiers, optional Zstandard compression and AES-256-GCM |
| [SQLite layer](src/vaulttrail/database.py) | Read transactions, single-writer snapshots, encrypted manifests and authentication of reused data |
| [Repository](src/vaulttrail/store.py) | Catalog updates, integrity verification, retention, password changes and replicas |
| [Restore](src/vaulttrail/restore.py) | Staging, digest verification, readback and atomic publication without replacement |
| [Qt worker](src/vaulttrail/worker.py) | Serialized operations, progress and cooperative cancellation outside the UI thread |

Read the [format and transaction design](docs/format.md) and [operating limits and recovery guide](docs/recovery.md). This project has no independent security audit. Keep another tested backup of important files. Use a trusted local filesystem, a trusted destination parent and a quiet source. Live databases, links, special files, ACLs, extended attributes and alternate data streams require other backup methods.

## Development

```sh
python -m pip install -e ".[dev]"
python -m pip check
ruff check .
ruff format --check .
python -m mypy
python -m pytest -q
python -m pip wheel --no-deps . -w dist
```

The suite includes a process killed before commit, a competing writer, an output name claimed during restore, altered encrypted records, a damaged staged file, content shifts, calendar retention and Qt workflows. The [CI workflow](.github/workflows/tests.yml) also checks that one system can read a vault produced on the other.

On Windows, install `python -m pip install -e ".[desktop,build]"` and run `python tools/build_windows.py --msi`. This builds `dist/VaultTrail/VaultTrail.exe`, runs a recovery check inside the frozen app and creates an unsigned per-user MSI. The build extracts the installer into a temporary directory, checks each file against the standalone build, repeats the recovery test and writes a SHA-256 checksum. Omit `--msi` for the portable directory alone. Keep the entire directory together. The build downloads pinned Qt license texts and, for the installer, WiX 3.14.1 binaries. The application itself works offline.
