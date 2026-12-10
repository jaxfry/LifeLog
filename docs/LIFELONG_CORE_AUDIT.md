# Lifelong core: architecture gate and next School milestone

Audit date: 2026-10-22. Implementation inspected: `9418ab8`.
This is an assessment and implementation order, not a claim that the missing
behavior below has been implemented. Preserve the modular monolith and existing
history. Limit boundary changes to those needed for an independent base and one
complete daily workflow.

## Governing requirement

LifeLog is a lifelong personal intelligence system. School is an optional domain
with courses, assignments, grades and submission semantics. Sources acquire
observations; the shared base owns memory, commitments, progress, scheduling,
planning, evidence, correction and the assistant's general mechanisms.

Turning off School must leave personal capture, history, commitments, planning and
reminders operational. Graduating must not change the database used for memory or
implicitly resolve unfinished commitments. One task can have domain-specific
details and several sources of evidence without becoming several active tasks.

## Findings against the five requirements

| Requirement | Finding | Evidence and consequence |
| --- | --- | --- |
| School is optional | **Fails currently** | Shared intake, workload and planning query School tables unconditionally. The model package eagerly imports School, and application composition registers School routes/jobs without a module enable boundary. |
| Tasks are universal | **The records support it; services are coupled** | `Commitment`, progress, breakdowns, focus sessions and plan blocks do not require course identifiers. School's `AcademicWork` references a shared commitment. The planner nevertheless reads academic estimates and class meetings directly. |
| Observations are not automatically truth | **Useful safeguards; incomplete complete-workflow proof** | Passive activity produces pending progress; explicit completion is a user report. Source identity/revision links and evidence exist. Matching a typed announcement to a later LMS assignment, accepted workload promotion, revision side effects and verified submission need an integrated scenario. |
| Intelligence is reusable | **Shared assistant and task primitives; follow-through incomplete** | The assistant uses shared scoped tools. Current workload selects the earliest eligible task and a start duration. It does not select a concrete breakdown step or learn which intervention caused useful action. |
| History survives productivity changes | **Storage supports it; active-work policy needs correction** | Captures, Events and evidence persist independently of School's current view. However, term-end filtering can hide unresolved work. Future deadlines are carried forward only while still future, so overdue work can disappear after the deadline. |

Code supporting these findings:

- [Generic commitment and progress records](../server/app/models/files.py).
- [School facets referencing commitments](../server/app/models/school.py).
- [Eager School model registration](../server/app/models/__init__.py).
- [Shared intake's course lookup and School creation](../server/app/services/intake.py).
- [Shared workload's School joins and start suggestion](../server/app/services/workload.py).
- [Planner's School meetings, estimates and fingerprints](../server/app/services/planning.py).
- [Term-end filtering](../server/app/services/school.py).
- [Source reconciliation](../server/app/services/school_reconciliation.py).
- [Conservative progress inference](../server/app/services/progress.py).

### Runtime checks, beyond import inspection

A disposable in-memory SQLite schema was created with **61 base tables and all
10 School tables absent**. The normal repository services were exercised against
that schema; no production database was used or changed.

| Check | Actual result |
| --- | --- |
| Create a generic passport commitment and its due reminder | Pass |
| Rewind a personal note and activity observation | Pass |
| Calculate exactly 3,600 seconds of recorded activity | Pass |
| Interpret a personal dentist reminder | Fail: `no such table: course_sections` |
| Read the personal workload | Fail: `no such table: academic_work` |
| Generate a personal plan | Fail: `no such table: class_meetings` |

This checks table independence with the code installed. A separate fresh-process
probe deliberately made `app.models.school` unavailable: importing the generic
commitment service failed through eager model-package registration. Package
independence therefore also fails; empty School data is not an equivalent test.

Existing targeted SQLite regressions for School, commitments, intake and assistant
context: **48 passed, 1 PostgreSQL-only test skipped**. The previous full 325-test
PostgreSQL pass establishes implementation confidence for its scenarios. These new
boundary failures are gaps that suite did not cover.

## Change only the boundaries that matter

1. **Make domain composition explicit.** Load/register enabled domain routes,
   tools, jobs and processors at application composition. Base imports must work
   with School unavailable. Keep historical domain tables and records when a
   domain is disabled; disabling is not deletion or a schema downgrade.
2. **Give the planner domain-neutral inputs.** Its inputs should describe busy
   intervals, effort estimates, prerequisites and input revisions. An optional
   School contributor supplies those from meetings and academic estimates. An
   absent contributor supplies nothing. Keep ownership and area privacy enforced
   before these inputs reach the planner. A second domain can contribute inputs
   without editing the commitment engine or scheduling algorithm.
3. **Separate capture interpretation from School enrichment.** The base preserves
   the original and creates generic task/context proposals. Enabled School logic
   can recognize a course and attach academic details. Generic notes must not
   require course lookup or School installation. General date arithmetic belongs
   to the shared capability even when School supplies the vocabulary.
4. **Separate visibility from obligation state.** Archiving a term or disabling a
   life area changes its presentation and acquisition. It must not silently
   complete, cancel or hide an accepted open commitment from the global workload.
   Explicitly archive/cancel irrelevant work or carry it forward. Old imports may
   remain historical without automatically asserting that every old task is open;
   that policy must be inspectable and configurable.

This does not require a new plugin framework, a generic ontology rewrite, separate
microservices, a second assistant, or a new memory store. Literal compatibility
keys such as old `schoolwork_due` reminder identifiers are harmless compared with
unconditional domain queries; preserve compatibility while removing execution
dependencies.

The boundary gate passes when a School-absent test can capture a personal task,
read memory, plan around generic constraints, record progress and deliver/cancel
its reminder. A small test contributor representing another life area must supply
busy time and effort without modifying the core planner. Also test disabling and
re-enabling School with existing history and unresolved work intact.

## Next milestone: from knowing about homework to helping finish it

Build one complete School loop using the existing foundations. Avoid expanding
other domains or further enriching memory infrastructure during this milestone.

### 1. Discover and maintain one accurate workload

Use one school source actually available to the user. Short typed classroom
announcements remain essential: the user will not record lessons, and an LMS
cannot discover announcements that were never published there.

- Preserve the observation and source identity; reconcile repeats and revisions.
- Link a typed announcement and later source discovery to one canonical task.
  Ambiguous matches need one correction; matching titles alone are insufficient.
- Define a clear acceptance policy. Authoritative structured source data can be
  accepted under the user's configured policy; uncertain changes need review.
  Initial source work must not remain invisible between a suggested state and
  an accepted-only workload. Currently `_reconcile_work` creates suggested work,
  while `current_workload` lists planned/in-progress commitments.
- Keep the last accepted obligation actionable while a revision awaits a decision.
  A reviewed change updates its schedule/history and invalidates stale alerts and
  plan blocks. Preserve existing supersession lineage during any transition to a
  stable canonical identity; do not rewrite historical evidence.

### 2. Choose attention and a concrete next step

Use deadlines, explicit priorities, prerequisites, available time and known effort.
Unknown effort stays unknown. Distinguish scheduling a brief start from predicting
completion. Reuse generic work breakdowns for an actionable suggestion such as
"Open the worksheet and attempt question 1 for five minutes."

The same proposal/acceptance/start mechanism must work for passport renewal,
meeting preparation or a personal project. School contributes assignment context;
it does not own the action mechanism. Keep the current interactive assistant
read-only; explicit commands can accept a suggestion or start a focus session.
Background writes need a separately defined policy and evaluation gate.

### 3. Record progress and verify outcomes

- Record started, blocked, resumed and completed work with its evidence and time.
- Treat passive activity as possible progress, never proof of completion.
- Distinguish a user saying "finished" from a source reporting a submission.
  Submission verification needs the source receipt/state, assignment, attempt and
  observed time. No available receipt means unknown verification.
- Reconcile late, repeated and revised submission states without moving a newer
  attempt backward. Verified submission and commitment completion currently have
  separate storage; the complete lifecycle has not yet been demonstrated.

### 4. Learn which assistance helps

Record suggestion acceptance, explicit dismissal/snooze, starting work, blockers
and reported/source-verified outcomes through a domain-neutral interaction history.
Use these to adjust bounded suggestion timing and frequency. An undelivered or
unopened notification is not proof the user rejected its advice. Avoid adding a
new daily reporting chore or a continuous background model loop.

### Acceptance scenario and real-week pilot

One scenario must exercise the whole chain: source discovers assignment, a typed
announcement corroborates it, a personal task shares the workload, a useful next
step is offered, the user starts, becomes blocked, resumes, receives a changed
deadline, finishes and obtains a source submission receipt. Assert one current
assignment, preserved evidence/history, correct progress and cancellation of stale
actions. Repeat with uncertain identity, missing source coverage, late receipts and
School disabled. A missing receipt must remain explicitly unverified.

Then run a real school week. Compare known announcements with captured work and
measure missed obligations, duplicates, corrections, stale alerts, assisted starts,
confirmed outcomes and unwanted interruptions. Record whether suggested steps
were useful, not merely whether notifications were sent. The pilot is part of
acceptance; fixture passes cannot establish useful real-world behavior.

## Implementation status (2026-10-22)

The domain-boundary defect is repaired:

- `app.models.__init__` no longer registers School tables; importing the base
  model package works with `app.models.school` unavailable.
- Application and worker composition register School routes, tools, capture
  hooks, jobs and planning contributors only when `SCHOOL_ENABLED` is true.
  Disabling School restores the base tool registry instead of leaving stale
  domain handlers.
- Shared intake, workload and planning no longer query School tables. School
  supplies busy intervals and effort estimates through the optional
  `planning_inputs` contributor; the base planner is unchanged.
- The fresh-process probe
  [`server/tests/probes/core_without_school.py`](../server/tests/probes/core_without_school.py)
  passes with the School package and all ten School tables absent. It captures
  a personal task, plans around a non-School busy interval and effort estimate,
  records focus progress, completes the task, cancels the pending reminder,
  reads history, retrieves the note, and confirms that School routes and tools
  are absent.
- Historical School rows are not deleted when the domain is disabled. Disabling
  composition is not a schema downgrade or a data migration.

This resolves the confirmed architectural defect. It does not yet prove the
full assignment-to-outcome workflow or a real school week; those remain the
next milestone.
