# Storage format and transaction design

Version 1 stores an entire history in one SQLite database. SQLite manages locking and crash recovery. The application encrypts record payloads before binding them to SQL statements. A cleanly closed repository normally has one file. A live or interrupted writer can also have a rollback journal.

```mermaid
flowchart LR
    P[Passphrase] -->|Argon2id| W[Wrapping key]
    W -->|Open envelope| K[Repository key]
    K -->|HKDF| C[Catalog key]
    K -->|HKDF| M[Manifest key]
    K -->|HKDF| D[Chunk key]
    K -->|HKDF| I[Content ID key]
    C --> H[Ordered catalog]
    H -->|Snapshot ID + digest| S[Manifest]
    M --> S
    S -->|Ordered chunk IDs| B[Chunks]
    D --> B
    I -->|Check content IDs| B
```

## On disk

SQLite `application_id` is `0x5654524c` and `user_version` is `1`. The [schema](../src/vaulttrail/schema.sql) contains three tables:

| Table | Visible fields | Encrypted contents |
| --- | --- | --- |
| `header` | Format version, random 16-byte repository ID, key envelope, catalog ciphertext | Generation, ordered snapshot list, labels, timestamps, counts, pin state, manifest digests |
| `manifests` | Random 16-byte snapshot IDs and ciphertexts | Snapshot ID, relative paths, entry types, times, executable flags, lengths, SHA-256 digests and ordered chunk references |
| `chunks` | 32-byte repository-specific content IDs and ciphertexts | Raw or compressed content |

The catalog and manifests are UTF-8 JSON validated by [strict models](../src/vaulttrail/models.py). Binary identifiers appear as lowercase hex inside JSON. The catalog references the SHA-256 of each manifest's **exact serialized plaintext**. Verification uses the original bytes before parsing, so reformatting JSON is unnecessary. Directories must precede their children. Empty files have a digest and zero references.

### Key envelope

1. Generate a random 32-byte repository secret. Generate a separate random 16-byte salt for each passphrase wrap.
2. Encode the passphrase as UTF-8 without trimming or Unicode normalization. Derive 32 bytes using Argon2id with 65,536 KiB, three iterations and four lanes. Version 1 fixes these parameters.
3. Seal the repository secret with AES-256-GCM. The 76-byte envelope is `salt[16] || nonce[12] || ciphertext[32] || tag[16]`. Associated data is `vaulttrail/v1/key/ || repository_id || salt`.
4. Derive four 32-byte keys from the repository secret with HKDF-SHA256, using the repository ID as salt. The application prefixes `content-ids`, `objects`, `manifests` and `catalog` with `vaulttrail/v1/` for HKDF `info`.

A passphrase change generates a fresh envelope and reseals the catalog in one write transaction. An already-open connection checks the envelope on the next operation and asks the caller to reopen if it changed. The repository key and existing encrypted chunks stay the same. See [key rotation limits](recovery.md#changing-the-passphrase).

### Encrypted records

The `cryptography` library provides AES-GCM, HKDF and Argon2id. Each seal uses a fresh random 12-byte nonce. Stored bytes are `nonce || ciphertext || tag[16]`. The plaintext starts with `R` for raw bytes or `Z` for one Zstandard frame. The writer tries compression at level 3 for inputs of at least 128 bytes and keeps it only when smaller. The reader authenticates the encoding byte along with the payload, checks the frame length and window size, and rejects trailing frames.

All associated data starts with `vaulttrail/v1/`. The following fields are concatenated as bytes, without hex encoding:

| Record | Following fields | Decoded size limit |
| --- | --- | ---: |
| Chunk | `chunk/`, repository ID, HMAC-SHA256 of the uncompressed content under the content ID key | 1 MiB |
| Manifest | `manifest/`, repository ID, snapshot ID | 64 MiB |
| Catalog | `catalog/`, repository ID, SHA-256 of the envelope | 8 MiB |

The reader checks each chunk address after decompression. Separate repositories produce different IDs for the same bytes. A replica deliberately shares its source's identity and keys.

## A snapshot from start to commit

1. `BEGIN IMMEDIATE` reserves the writer slot. The operation reads and authenticates the current catalog inside this transaction.
2. Enumerate the source and check for unsupported names, links, special files, Unicode and case collisions. Keep a fingerprint of each entry: device, inode, mode, size, modification time and either POSIX change time or Windows creation time. Windows reports some execute bits from the filename alone. Exclude those hints from the comparison and compare the open handle's change time before and after the read.
3. Read each regular file in order. Compare the path and open handle with the recorded fingerprint, then check the handle again after reading. FastCDC uses 64 KiB minimum, 256 KiB target and 1 MiB maximum boundaries. The streaming reader retains the uncertain suffix across 4 MiB reads. A file's last block may be shorter than the minimum.
4. Compute each address from the original bytes. Authenticate and compare an existing block on its first use in this snapshot. Insert a new block once, even if many paths reference it. Compute a separate SHA-256 over the complete file stream.
5. Repeat the enumeration and compare it with the first scan. Create the encrypted manifest, append the snapshot to the catalog and increment the generation. The final cancellation check runs before commit. Errors roll back all inserts and the header update together.

The operation reads every source file on every run. This avoids trusting timestamps as a content cache. Memory use includes the source fingerprints, manifest entries and sets of chunk IDs. The engine streams file content; total memory still scales with entry and reference counts.

## Integrity, retention and publication

**Verification.** A reader runs inside one SQLite read transaction. Full verification runs `PRAGMA quick_check`, checks the authenticated manifest ID, digest and counts, then reads every file in reference order. The set of distinct chunk IDs must have the same size as the chunk table. The number of successfully read distinct manifests must match the manifest table. Missing references fail during lookup. Extra records fail the cardinality check. A scoped verification omits unrelated versions and the orphan check.

**Catalog anchor.** The lowercase hex digest of `SHA-256(repository_id || envelope || encrypted_catalog)` identifies the current header. The anchor binds an expected catalog; authenticating the referenced data still requires verification. Older valid vaults remain valid in isolation.

**Retention.** Compute the snapshots to keep and subtract their chunk IDs from all IDs referenced by the deletion set. The preview digest covers the catalog anchor, policy, exact removal list, sorted dead chunk IDs and reclaimable payload size. An apply operation recomputes this digest under the writer lock, verifies all snapshots, deletes the selected manifests and unshared chunks, then reseals the catalog. Stored reference counters are unnecessary. `VACUUM` uses a separate SQLite transaction.

**Restore.** Create a sibling staging directory. For `--only`, include the exact entry, its ancestors and its descendants. Create files exclusively, authenticate each chunk, verify the file length and digest, flush and sync, then reopen every staged file to check its bytes against the manifest. Apply directory times from leaves to root. Publish with Windows no-overwrite rename, Linux `renameat2(RENAME_NOREPLACE)` or macOS `renamex_np(RENAME_EXCL)`. Unsupported systems fail closed. POSIX paths also sync the parent directory. The tests target Windows and Linux.

**Replica.** Hold a consistent read transaction while SQLite copies committed pages to a staged file. Reopen that copy read-only, compare the source anchor and perform a full verification. Publish only after successful checks. One copy protects against a device failure only when stored on an independent device.
