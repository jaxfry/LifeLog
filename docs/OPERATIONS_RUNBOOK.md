# LifeLog Operations Runbook

This runbook is the release procedure for the Grade 12 School deployment. A green
unit-test suite is not a substitute for these drills.

Run all safe local release gates together:

```bash
cd server
uv run python -m scripts.verify_school_release
```

For the destructive isolated-PostgreSQL test pass, set `TEST_DATABASE_URL` to a
database whose name contains `test`, add `--postgres`, then recreate it from
Alembic migrations afterward. Add `--signed-ios` only on a Mac with the Xcode
license accepted and an available simulator; a real signed-device recording drill
is still required separately.

## Backup and restore

Create a new bundle outside live storage:

```bash
cd server
DATABASE_URL='postgresql+asyncpg://…' uv run python -m scripts.backup_lifelog /backups/lifelog-YYYYMMDD
```

The bundle contains a custom PostgreSQL dump, a storage archive, and SHA-256
checksums. The backup command refuses symlinks and existing output paths. The
`pg_dump`/`pg_restore` major version must match the server major version; set
`PG_DUMP_BIN`, `PG_RESTORE_BIN`, and, if needed, `PG_PSQL_BIN` to the matching
client paths. LifeLog refuses a mismatched client before creating a backup or
touching storage.

Restore only during a maintenance window. Stop the API, workers, and scheduler;
then name the target database explicitly:

```bash
cd server
DATABASE_URL='postgresql+asyncpg://…' uv run python -m scripts.restore_lifelog \
  /backups/lifelog-YYYYMMDD --confirm-database lifelog_db
uv run alembic current
```

Restore validates every checksum and archive path before touching live data. It
stages storage, swaps it, and runs PostgreSQL restore in one transaction. A failed
database restore puts the previous storage directory back.

Monthly, restore the latest backup into an isolated database and storage directory,
then verify row counts, random original hashes, current Alembic revision, School
Today, one cited class transcript, and one capture export.

## Worker crash and queue recovery

1. Upload a multi-page document and a segmented mock class.
2. Stop one worker after a job acquires a lease.
3. Wait past the lease expiry and start a worker.
4. Confirm the same job is reclaimed, attempts increment, no duplicate evidence or
   schoolwork appears, and the outbox becomes dispatched.
5. Confirm terminal failures appear in the unified Inbox/processing failure view.

The automated lease/idempotency tests cover mechanics; this drill verifies Redis,
ARQ, PostgreSQL, and storage together.

## Source-secret key migration

1. Set the replacement material as `SOURCE_SECRET_KEY`.
2. Put the retired material in `SOURCE_SECRET_PREVIOUS_KEYS`.
3. Call each connection's secret-rotation endpoint.
4. Poll every source successfully and confirm each stored `key_version` advanced.
5. Remove the retired key and restart all processes.
6. Poll again. Any decryption failure blocks release.

Never reuse the same material while merely incrementing `key_version`.

## Storage/provider outage

- Make storage temporarily read-only: new capture preservation must fail visibly;
  no UI may say “safe” or “verified.” Restore access and retry.
- Disable transcription, vision, embedding, and assistant providers separately.
  Originals and lexical text must remain available; affected stages must be skipped
  or retried with a visible quality/failure state.
- Alert on low free storage, oldest pending outbox/job age, expired leases, open DLQ,
  upload backlog, unreviewed consequential School items, and daily AI budget use.

## Signed iPhone release gate

On the actual signed build, run at least three full timetable-length recordings,
one offline, one interrupted by a call/audio route change, and one backgrounded.
Include photos, a scan, bookmarks, and a note in every bundle. Compare all local and
server SHA-256 hashes, verify recovery after force quit, and open transcript timestamp
and image/page citations. Zero lost finalized segments is required.
