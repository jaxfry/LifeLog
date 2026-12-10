# School pilot: assignment → action → outcome

**Current local setup:** use [Pilot quick start](PILOT_QUICKSTART.md). The
historical environment and test counts below predate the persistent Compose
pilot on schema 034 at http://127.0.0.1:18080.

**Current source decision:** the real obligations are in **Microsoft Teams**. A
Teams adapter is deliberately deferred because the user is still defining that
integration. The pilot path is therefore **manual School work with pasted
instructions**, using the same School models, commitments, evidence, planning,
progress and submission machinery that a future Teams adapter will use.

This is a web-first pilot. The signed iPhone build is not a prerequisite for
the basic workflow.

## The complete loop

1. **Discover / enter**
   - School → Work → **Add work**.
   - Enter the course, title, instructions, due time, submission method and an
     effort range. The item is stored as an `AcademicWork` plus one shared
     `Commitment`; manual entries are marked user-confirmed.
   - A future Teams adapter will emit the same source observations into
     `reconcile_school_observation`, so no second task system is needed.

2. **Understand and reconcile**
   - A source assignment from Canvas, Classroom, or another verified source now
     defaults to accepted and enters the actionable workload when it has a
     reliable deadline. An explicit `review` policy still keeps it suggested.
   - One canonical `Commitment` is shared even when a screenshot, note, or
     source record also mentions it.
   - Instructions, source revision, evidence span and schedule history remain
     inspectable.

3. **Prioritize**
   - `GET /api/v1/workload` returns every open item with estimated minutes,
     confirmed minutes, remaining effort, deadline, blockers and a deterministic
     priority score/reason.
   - The recommendation considers deadline urgency, whether work has already
     started, whether the remaining effort fits the available window, and
     confirmed progress. It is still deterministic; it does not ask a model to
     invent a priority.
   - The School **Today** page uses the School-scoped workload and shows the
     suggested start.

4. **Help me start**
   - The suggestion names one concrete action from the captured instructions or
     a work-breakdown item, quotes the source, and states its uncertainty.
   - **Begin** starts a focus session with the suggestion token, so a stale
     suggestion is rejected rather than silently used.
   - The work detail shows the original instructions, evidence, source revision,
     estimates, breakdown steps and plan blocks.

5. **Follow progress**
   - Focus start/finish records time as confirmed progress without claiming the
     assignment is complete.
   - Work detail supports manual “Log work” minutes.
   - Pauses, blocked sessions, skipped sessions and changes remain linked to the
     commitment.

6. **Verify the outcome**
   - **I worked on it** records confirmed minutes and moves the task to
     in-progress.
   - **I finished it** records a user-reported finished outcome with
     `verified: false`.
   - **I submitted it** records a user-reported submission state and
     `verified: false`; it is not treated as an authoritative receipt.
   - A connected source receipt can later mark the commitment verified and
     completed. A stale source update cannot move a newer submission backward.

## Durable pilot environment

The development pilot runs on an isolated **PostgreSQL 18 + pgvector 0.8.7**
cluster migrated from zero through Alembic **033**. It is a real PostgreSQL
database with the same schema the deployment uses, not SQLite.

A checksum-verifiable backup and restore drill has passed:

- synthetic user and School commitment created;
- storage file added;
- `scripts.backup_lifelog` produced a manifest with SHA-256 checksums;
- `scripts.restore_lifelog` restored into a **separate** database and storage
  directory;
- the restored row, original storage file and checksums were verified.

This proves the local mechanism, not an off-site production deployment.
Before relying on it for important school obligations:

- take a fresh backup after entering real data;
- copy the bundle off the development machine;
- keep the parallel assignment list until discovery/deadline accuracy is
  demonstrated;
- run the restore drill again against the deployment database.

The local server is at **http://127.0.0.1:8000**; it is not a production host.
The configured AI provider may process pasted assignment text; do not paste
sensitive material that the provider should not retain.

## Pilot protocol

For a controlled school week:

1. Set up the term, courses and at least one class time.
2. Enter every assignment from Teams manually, pasting the instructions.
3. Keep a parallel assignment list for comparison.
4. Each day open **School → Today**:
   - check the suggested start;
   - begin the focus block;
   - finish with worked/finished/submitted as appropriate.
5. Record:
   - missed obligations;
   - duplicate tasks;
   - wrong deadlines;
   - unhelpful starts;
   - times LifeLog was quiet when it should have surfaced something;
   - times it interrupted without consequence.
6. At the end of the week, compare the parallel list with LifeLog’s completed,
   unfinished and unverified items.

The pilot succeeds only if LifeLog reduces missed obligations, planning effort,
or difficulty starting — not merely if the data is accurate.

## Current gaps

- No Microsoft Teams adapter yet.
- Manual “finished” and “submitted” are intentionally unverified.
- Advanced autonomy, behavioural prediction, continuous surveillance, Takeout
  import and historical reprocessing remain out of scope.
- The real-life school week has not happened. That is the next evidence gate.

## Implementation verification

- SQLite: **382 passed, 5 skipped**.
- PostgreSQL/pgvector: **384 passed, 3 skipped**.
- Alembic head: **033**; clean migration from zero through `033` on PostgreSQL 18.6 with pgvector 0.8.7.
- Backup and restore drill: checksums and restored user/commitment/storage verified.
- Web lint and production build: pass.
- Server: `http://127.0.0.1:8000`, with `/api/v1/workload` and `/api/v1/school/work/{work_id}/outcome`.
