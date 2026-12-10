# Your local LifeLog pilot

Open **http://127.0.0.1:18080** on this Mac.
Your generated password is in the private `.pilot/LOGIN.txt` file.

## First session

1. **Home:** write freely in “What’s on your mind?” and **Save note**. The original is saved first; memory processing continues in the background. Clear obligations become shared work with quoted next steps after understanding finishes. Capture status shows these stages separately. Uncheck AI processing to store only. Use **Memory & capture** for files or restricted visibility.
2. **Ask LifeLog:** type a question on Home and choose **Ask LifeLog**. Review it in the assistant, choose a conversation memory mode, then send. School and Life Areas are optional.
3. **School → Add assignment:** paste a Teams title and its full instructions. Add the due time and submission method if known. Choose an existing course, type a new course name, or leave it for later. No school-year setup, recording acknowledgement or capacity estimate is required. Effort estimates are optional.
4. **Home or School → Today:** inspect the **Suggested start** and its quoted evidence, then **Begin**. Work inferred from notes opens a shared work detail with steps and progress; manually entered assignments keep their assignment detail. Finishing a focus session records time, not completion of the whole obligation.
5. Use **I finished it** when the work is ready. It remains actionable until delivery. Actually turn it in in Microsoft Teams, then separately select **I submitted it** in LifeLog. That is your report, not an independently verified Teams receipt.
6. Use **Timeline** to explore history. Sources, files, devices, detailed analytics and settings remain available under **Explore & manage**.

No Teams adapter is installed. LifeLog does not submit assignments, verify Teams receipts, or autonomously perform the assistant's suggested actions.

## Start, stop, backup

Keep OrbStack/Docker running. From the repository root:

```sh
uv run --no-project python scripts/pilot.py start
uv run --no-project python scripts/pilot.py status
uv run --no-project python scripts/pilot.py stop
uv run --no-project python scripts/pilot.py restart
uv run --no-project python scripts/pilot.py backup
```

For an intentional fresh start, `uv run --no-project python scripts/pilot.py reset --yes`
deletes the pilot database, Redis queues and stored files, rebuilds and migrates,
then recreates the account with the existing login. Configuration and existing
backups remain. Devices and sources must be reconnected. See the
[instance recovery report](INSTANCE_RECOVERY.md) for the review and live checks.

Closing the browser does not stop LifeLog. Stop/restart preserves the database, Redis, files, and account. **Do not run `docker compose down -v` on the pilot**: that deletes its database/Redis volumes.

The pilot uses Compose project `lifelog-pilot`, PostgreSQL/pgvector on schema 034, persistent Redis, an ARQ worker, a backend scheduler, and a built web app with a same-origin API proxy. The web is on port 18080; the API is also published on port 8000 for device access.

Storage is `.pilot/storage/`; private runtime configuration is `.pilot/config.env`. Do not commit or share `.pilot/`.

Backups are under `.pilot/backups/<timestamp>/`. The backup pauses web/backend/worker writers briefly, dumps PostgreSQL using its matching container client, snapshots Redis, archives storage, and records SHA-256 checksums. It also saves the private runtime configuration needed for recovery. It then resumes only services that were already running. A control lock prevents overlapping pilot commands/backups.

The macOS LaunchAgent `com.lifelog.pilot-backup` checks hourly while logged in and takes a backup if the last completed backup is more than 24 hours old. It skips a stopped pilot and retries on a later check. Its output is `.pilot/backup-schedule.log`; `status` shows the last backup. These are **local backups**, not protection against losing the entire Mac. Copy a completed bundle to your own secure external backup location.

## AI and verification limits

OpenRouter is configured using the existing key. The assistant and note extraction use `deepseek/deepseek-v4.1-flash-1017`. The configured daily AI budget is US$5. Text submitted for AI processing is disclosed to OpenRouter and its upstream model host. The assistant can still fail or reject an uncited answer; retry rather than treating an error as a saved answer.

Live HTTP/API verification covers notes and worker processing, complete manual instructions, grounded starts, progress, preparation versus submission, and cited answers. Backup restoration and application restart are checked with synthetic data before clearing it. Browser automation was denied access to both Zen and Chrome, so actual browser clicks remain unverified. The production web build and same-origin routing are checked; please report any UI blocker during your first session.

The initial handoff used a clean account after synthetic verification. Subsequent UX updates preserve existing records and take a new backup before deployment. The first-use update requires no schema change (still 034). It is verified with 420 passing non-live backend tests, 38 passing tests against a freshly migrated PostgreSQL/pgvector database (including concurrent first assignments), frontend interaction tests, lint and a production build. These are correctness checks, not proof of daily usefulness or a substitute for browser layout testing.

The subsequent [memory-to-action update](MEMORY_TO_ACTION.md) also requires no migration. Settings → Attention → Notes into actions controls automatic activation, review first, or memory only. Date-only deadlines display a date with no invented hour. Finishing work and recording required submission remain separate, user-reported outcomes.
