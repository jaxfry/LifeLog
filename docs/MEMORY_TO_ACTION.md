# Notes into actionable work

The general note reader now proposes obligations alongside its grounded memory observations. A separate durable `action_reconciliation` job applies clear proposals through the existing shared commitment services. It uses the existing outbox, owner lifecycle lock, claims, privacy policies, dependency invalidation, work breakdowns and planning services. There is no separate task store or School dependency.

## User behavior

- Save a note normally. Its original is preserved first. Capture status separately shows indexing, understanding and actionable reconciliation.
- Clear first-person obligations appear in Home's workload. Open a work item for its source excerpt, grounded Suggested Start, steps, focus sessions and progress.
- Finishing preparation is separate from submission, delivery or payment when the source requires that stage. Reports remain user-reported; LifeLog does not independently verify them or perform delivery.
- School may add a lens to the same records. Courses and terms are not required. Classroom context and speculative creative ideas are retained in memory without becoming homework.
- Settings → Attention → Notes into actions controls automatic activation, review first, or memory only. Ambiguities and reported completion proposals use one review per reading rather than an Inbox item for every observation. Automatic activation does not imply permission to interrupt with notifications.

## Interpretation and reconciliation

Action titles, steps, deadline phrases and fulfillment requirements retain source quotes and claim/capture provenance. Dates resolve against the original capture timestamp and timezone. A calendar-only deadline is stored as `data.due_date` with `due_at = null`; planning uses an internal next-local-midnight boundary without presenting that as a stated deadline hour. An explicitly requested date-only reminder uses a separate 09:00 scheduling policy.

Quick intake and model readings share identity matching and owner serialization. Repeated processing is idempotent. Conflicting deadlines and uncertain identities require review. Existing manually entered work remains authoritative: a matching note can supply evidence, but this bridge does not silently replace its instructions or fields. Old undated or past obligations from captures over 90 days old stay in memory instead of being reopened automatically. Conversation memory remains read-only with respect to task creation.

Processing exclusion and source privacy are rechecked when the action job runs. Source withdrawal invalidates dependent auto-created work and copied steps; unrelated manually entered work is preserved. The retained raw evidence follows the existing user-directed privacy/deletion policy.

## Deployment and verification

No database schema change is needed (head remains 034). Reader input version 5 triggers new interpretation when a saved note is retried, including preserving adjacent “just yesterday” qualifiers when the model extracts only a weekday. A failed action job can retry without calling the model again. Existing records are preserved; do not reset the pilot database.

Verification includes the exact original pilot note with a live provider against freshly migrated PostgreSQL/pgvector, deterministic policy/privacy/deletion/concurrency/retry/date/fulfillment tests, and a fresh-process probe with School's package and tables unavailable. Frontend interaction tests cover shared work details, focus restoration, and preparation versus submission. Backend lint and the production web build are checked.

Live model success on this note does not establish reliable interpretation of every input. Actual browser layout/click verification remains unavailable because computer access was denied. The pilot is for testing daily usefulness, not a claim of production readiness.

### Local pilot verification — October 24, 2026

The original saved pilot note was reprocessed without editing or re-entering it. Its text SHA-256 remained unchanged. Understanding and actionable reconciliation completed, producing exactly two active commitments visible in both whole-life and School workloads. The scholarship profile retained October 26 as a calendar-only deadline and separate preparation/submission steps. Haber–Bosch retained research, sources, writing and creative-choice steps without a deadline. The lab resolved to October 22, continuing October 26, and produced no homework obligation. Reinterpretation preserved both existing commitment IDs.

Suggested Start selected scholarship writing with its source quote. The live assistant answered “What do I need to do for school?” with citations and no tool-budget exception. The private verification conversation was removed afterward. Actual user work was never marked finished or submitted during verification.

The full isolated migrated PostgreSQL suite passed (447 non-live tests); subsequent focused tests covered the final temporal correction and reader-upgrade identity preservation (39 passed). The complete SQLite suite passed before that correction (441 passed, six PostgreSQL-only skips); the final affected capture/action/Core tests also passed. Ten frontend interaction tests, frontend/backend lint and a production web build passed. These counts describe checks performed, not a guarantee of model accuracy or pilot usefulness.
