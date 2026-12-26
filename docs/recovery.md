# Recovery guide and operating limits

## Before relying on a vault

1. Start with a small source folder on a trusted local disk. Close writers. Keep the vault outside the source tree and outside directories being synchronized while the database is open.
2. Make a snapshot, run `vaulttrail verify archive.vault` and save the returned `anchor` somewhere independent. Match it to this specific version of the catalog.
3. Run `vaulttrail replica archive.vault other.vault` with a new destination on a separate device. The replica uses the same passphrase. Back up your passphrase separately.
4. Run `vaulttrail verify other.vault --anchor HEX` using the saved value. Restore into a new folder with `vaulttrail restore other.vault latest recovery-test`. Open representative files and compare them with the originals. Rehearse this periodically, including after upgrades.

Keep an independent backup of important data. This is a portfolio project with a versioned format and automated recovery tests. It has no independent security audit or long-term compatibility guarantee.

## Diagnosing an interrupted or failed operation

| Symptom | Response |
| --- | --- |
| A backup process was killed | Keep the database and any adjacent SQLite journal together. Reopen on the original writable local volume so SQLite can perform recovery. Run `verify` before the next snapshot. |
| Another process is busy | Wait for the current operation to finish. A long read can delay a writer's commit. Retry the command, keeping the repository at the same path. |
| An unlock fails | Check the exact passphrase, keyboard layout and which copy you opened. Wrong credentials and envelope damage can look the same. There is no password recovery service. |
| A file or manifest fails authentication | Stop maintenance operations. Preserve the repository and compare with an independent replica. Try `verify VAULT ID` for another snapshot. A damaged shared chunk can affect multiple snapshots. |
| A restore fails | Check the destination parent, free space and the selected snapshot. Use a fresh name for every attempt. Normal failures remove the staging folder. A forced termination can leave `.vaulttrail-restore-*` containing plaintext. Inspect it before removing it. |
| Destination already exists | Choose a different name. Existing targets, including empty directories, are never replaced. If a failure followed the final rename, inspect and verify any published destination before retrying. |
| A confirmation is stale | Run `prune` without `--confirm` and review the new list of IDs. Old previews cannot authorize a changed plan. |
| Compaction needs more space | SQLite can require up to roughly twice the database size in free space during `VACUUM`. Freed pages can be reused without compaction. |

## Scope of protection

The design protects stored file contents, names, snapshot labels and file digests when a closed vault is copied without its passphrase. The SQLite layout, repository identifier, format version, record counts, encrypted lengths and repeated chunk IDs are visible. An observer with successive copies can notice growth and reuse. Authentication detects damaged records on access. It cannot prevent removal of the database or replacement with an intact older version. Use a separately trusted anchor to check for unexpected catalog changes.

An unlocked process holds keys and plaintext in memory. Python and Qt cannot guarantee erasure of all copies. The endpoint, filesystem, source, staging parent and operating system must be trusted. Avoid shared writable destination parents. Protect swap, crash dumps and restored plaintext separately. Do not redirect CLI output into a public log. The application sends no vault contents to a network service.

### Changing the passphrase

`passwd` changes how the current repository key is wrapped. Existing copies retain their old envelopes. Copies of the old envelope and passphrase can still unlock the underlying key. For a compromised key, restore from a trusted source and create a fresh vault with a new passphrase. The program does not perform secure erasure of old pages, devices or copies.

### Filesystem boundaries

- Snapshots are intended for stable directories. Double enumeration and fingerprint checks catch common edits during a read. They cannot provide an atomic view across files or replace a database's own backup facilities. Export live data first.
- The scanner rejects symbolic links, Windows reparse points, special files, repository aliases, reserved Windows names, backslashes, case and normalization collisions, and components ending in dots or spaces. Components can use up to 255 UTF-8 bytes. The archive limit is 128 components and 4,096 characters per relative path. Destination filesystems can impose tighter limits.
- The manifest preserves regular files, empty folders, relative paths, file and subdirectory modification times and the owner-execute bit where supported. The selected root directory itself is omitted. Hard-linked source files become independent copies. Ownership, ACLs, extended attributes, alternate data streams, sparse layout, birth times and full POSIX modes are outside the format.
- On POSIX, restored regular files use owner-only permissions and executable files gain owner execute. Windows inherits destination access control. The final rename prevents replacement by a competing creator. Hardware durability still depends on the OS, filesystem and storage device. Readback may use the OS page cache.
- Keep repositories on local filesystems with reliable SQLite locks and no-overwrite rename support. Do not rename an open vault or create hard links to it. Use `replica` for live copies. Explicit cancellation takes effect at operation checkpoints; an already committed operation remains committed.

## Demo data

The desktop demo creates a fresh directory under `QStandardPaths.AppLocalDataLocation/Samples/` on each run (normally `%LOCALAPPDATA%\VaultTrail\Samples\` on Windows). Hover over the vault name for its exact path. Demo files remain after closing the app so a restored folder stays available. Close the vault and move out any restores you want to keep before deleting a sample directory. The command-line demo uses the directory you supply. Both demos have a public passphrase and contain only generated data.
