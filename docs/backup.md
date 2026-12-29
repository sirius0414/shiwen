# Library backup and migration

[简体中文](backup.zh-CN.md)

Run these commands in the Shiwen environment on the server. Replace `LIBRARY`, `NEW_LIBRARY`, `BACKUP_FILE` and `BACKUPS_DIR` with local paths you control. Use a private directory outside the source tree. On macOS and Linux its owner must be the current user and group and other users must have no write permission. On Windows restrict the directory with its security settings. Use a local filesystem that supports atomic publication. On macOS and Linux this requires hard links.

Use the server to review practice eligibility. Some SQLite views depend on text and citation checks that Shiwen registers when it opens the library. A generic SQLite tool can inspect the underlying tables but may report a missing function if you query these views. A raw database copy can include active access grants and sessions. Use the encrypted backup and restore commands below when moving to another host.

## Make a copy and rehearse recovery

```sh
python -m shiwen.backup --lang en --db LIBRARY create BACKUP_FILE
python -m shiwen.backup --lang en verify BACKUP_FILE
```

Choose a new file in an existing directory. Enter a unique, high-entropy passphrase of 12–256 characters at the hidden terminal prompt. Keep it independently of the server. Preserve the exact characters, including spaces. There is no reset flow for an archive. The CLI does not accept a passphrase in arguments.

Creation reads a consistent snapshot, authenticates the saved records and checks their counts before publishing a file. Existing files are never replaced. Verification runs the restore procedure against a new in-memory database and checks counts, references, evidence offsets and database integrity. Allow enough RAM for a complete restored library. No running server is required for verification.

For a library larger than available memory, you can explicitly choose a private scratch directory for a full rehearsal.

```sh
python -m shiwen.backup --lang en verify BACKUP_FILE --scratch PRIVATE_DIR
```

Use an existing, local directory on an encrypted disk with space for the restored library. Grant access only to the current account. On macOS and Linux, use permissions 700. This option temporarily writes unencrypted records into a new `.shiwen-verify-` directory there. The program removes the directory on completion, including a rejected passphrase. Check for leftover directories after an abrupt shutdown. A rehearsal still uses memory for validation, decryption and temporary queries.

**Older files can still contain material you have deleted.** Review independent copies and their retention when removing data. Only recover files you trust.

## Move to a new server

1. Stop writes on the old server. Create a final copy and transfer it privately to the new host. Verify the copy there with the same Shiwen version.
2. Choose a new database file in a private directory. Run the following command and compare the displayed counts with verification.

```sh
python -m shiwen.backup --lang en --db NEW_LIBRARY restore BACKUP_FILE
```

3. A nonempty destination is rejected. If a check fails, the transaction rolls back. A newly initialized empty file may remain.
4. Start Shiwen with the restored library and set a new sign-in password. Review exclusions, including changes made after the copy. Keep only one writable server. Reauthorize each source, pair devices again and enable only the background work, retrieval, model use and reminders you intend. Review unfinished items and run them again when ready. Check the search index after enabling sources.

Imported messages stay protected even when an answer arrives late. A new host cannot determine the billing status of previous requests. To send a restored question to a model, open that record, review its input and approve the operation explicitly. Rebuilding local search indexes is independent of this approval.

The archive includes retained message revisions, timestamps for conversation titles and archive status, source aliases, exclusions, knowledge versions and evidence, relationships and their limits, the versions reviewed when accepting a relationship, manual topic edits, source separations, review history, corrections and selected preferences including focus periods. Device references become numbered origins. Review schedules are recalculated from the recorded self-assessments. Pending exercises expire. If an earlier format 1 archive lacks relationship boundaries, topic edits, source separations, reviewed version references, reasons for choosing a review format, hint templates, second-hint timestamps or conversation metadata timestamps, those fields stay empty.

Create and verify a backup before upgrading. Update the server first, then the desktop clients. Older releases may not recognize the fields in a new backup. For rollback, restore the pre-upgrade copy into an empty location.

Sign-in and pairing credentials, device grants, sessions, model configuration, backup settings, collection progress, unaccepted comparison drafts, queued jobs, search indexes and vectors stay out of the file. The new server starts with collection paused and source permissions off. Ordinary content can still be sensitive. Protect both the archive and the restored database.

## Schedule copies

```sh
python -m shiwen.backup --lang en --db LIBRARY configure BACKUPS_DIR --interval-days 1 --keep 7
python -m shiwen.backup --lang en --db LIBRARY run
python -m shiwen.backup --lang en --db LIBRARY status
```

Configuration enables a new schedule and stores the separate passphrase in the server user's system vault. The supported backends are macOS Keychain, Windows Credential Manager and Linux Secret Service. Run the server under the same user with access to the unlocked vault. Use manual copies when the vault is unavailable. Configuration creates the directory if needed.

A running server worker checks for due copies. `run` performs one due check, including the first copy. The default interval is one 24-hour day. The default retention is seven verified copies. Both options accept integers from 1 through 365. Times in CLI status use Beijing time. A failed attempt waits at least 15 minutes before retrying.

```sh
python -m shiwen.backup --lang en --db LIBRARY pause
python -m shiwen.backup --lang en --db LIBRARY resume
python -m shiwen.backup --lang en --db LIBRARY forget
```

Pausing keeps the schedule and its vault entry. Forgetting removes them and leaves the files in place. Reconfiguring starts a separate series and retires the previous vault entry. Keep the old passphrase for older files. Cleanup operates after a successful scheduled write and only within the current series. Manual files, files from earlier schedules and unreadable files need separate review.

Rotation reads all retained copies. The same server process can recognize files it has fully verified for this series and passphrase by comparing every byte of ciphertext through a digest. A restart requires full verification again. The server always decrypts and verifies each deletion candidate. Plan for disk reads across the entire retention period.

## File compatibility

Format 1 uses [Argon2id](https://www.rfc-editor.org/rfc/rfc9106) with a random 16-byte salt, 64 MiB of memory, three passes and four lanes. A fresh derived key protects each file using [AES-256-GCM](https://cryptography.io/en/latest/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.AESGCM). Each record block is authenticated, including its position, type and size. An authenticated final record contains the per-table counts. Blocks are limited to 16 MiB. Unknown table layouts and incomplete files are rejected. The filename, file size and filesystem timestamps remain visible.
