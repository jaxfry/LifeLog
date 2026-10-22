# LifeLog School System — Finish Plan

> Historical August checkpoint plan. The current user's text-first priorities,
> implementation and rollout are in [RELIABILITY_PLAN.md](RELIABILITY_PLAN.md) and
> [QUICK_CAPTURE_RUNBOOK.md](QUICK_CAPTURE_RUNBOOK.md). Lesson recording and its
> permission/full-length-recording gates are not requirements for this user.

**Status:** Implemented release candidate; deployment and real-device pilot gates remain  
**Audience:** Product, server, iOS, web, operations, and evaluation work  
**Primary target:** A dependable Grade 12 school assistant that reduces capture,
organization, planning, and task-initiation effort while keeping every important
conclusion grounded in inspectable evidence.

### Implementation snapshot (2026-08-31)

The product code through Milestone 6 is implemented. Migrations `018`–`027` add
the durable workflow, versioned embeddings, typed School state, class-bundle
metadata, timetable lineage, durable notification delivery, and grounded class
summaries and indexed lease recovery. Migration `025` removes a legacy same-name uniqueness rule that
conflicted with conservative identity resolution. The server, web client, and iPhone client now expose the complete
manual School loop; Canvas, Google Classroom, iPhone Calendar, and ActivityWatch
feed narrow observation contracts rather than owning School state.

The repeatable local release verifier currently covers the extraction corpus,
the complete backend suite, lint, the production web build, dependency audit,
and Swift parsing. The isolated PostgreSQL/pgvector suite, Alembic rebuild from
zero, real Redis enqueue/reclaim, storage-outage behavior, backup/restore, and
source-secret old-key to new-key migration have also passed.

The following are release evidence, not missing application code, and cannot be
manufactured in a source checkout:

- accept the Xcode license, select a signing team, and run the signed app on the
  actual iPhone;
- complete the full-length/offline/interruption recording matrix and verify local
  and server hashes;
- connect the real school provider tenant and validate its permissions and data;
- run a controlled real school week, expand the consented multimodal/assistant
  evaluation corpus, and confirm the release thresholds by source and modality;
- deploy behind TLS with production storage, backups, alerts, and provider keys.

Until those gates pass, call this a release candidate—not a promise that it can
replace the user's parallel school list on day one.

## 1. Product decision

LifeLog School is a **Life Area over the shared LifeLog memory**, not a separate
database, assistant, capture pipeline, or connector platform.

The finished system must make this loop dependable:

```text
capture class / board / handout / note
    -> preserve the original immediately
    -> transcribe, OCR, and index exact evidence
    -> identify courses, topics, assignments, tests, and changes
    -> ask only about consequential ambiguity
    -> maintain one trusted workload
    -> propose a realistic daily plan
    -> help the user start and record progress
    -> answer questions with page, image, and timestamp citations
    -> revise the plan when reality changes
```

The system is finished only when the user can rely on that loop without also
maintaining a second assignment list as a safety net.

## 2. Product promise and non-goals

### Product promise

1. One tap starts a class recording; a photo, scan, note, or file is equally easy.
2. A successful local save is never confused with upload or processing success.
3. Originals survive offline use, interruptions, app restarts, and retryable failures.
4. Important school facts retain exact evidence and an explanation of why LifeLog
   believes them.
5. Assignments, tests, quizzes, projects, readings, and due-date changes appear in
   one reviewed workload.
6. Today presents a realistic next action and daily workload, not an overwhelming
   database dump.
7. Progress derived from passive signals is always labeled and conservative.
8. The assistant can explain lessons, locate what a teacher said, generate practice,
   and simulate plans without silently changing authoritative state.
9. Missed work causes a calm replan, never shame copy or a growing wall of overdue
   scheduled blocks.

### Non-goals for the first finished release

- LifeLog will not secretly begin microphone recording.
- It will not infer that an assignment is complete from app or browser activity alone.
- It will not auto-merge courses or overwrite consequential deadlines from semantic
  similarity.
- It will not estimate grades or mastery without identifiable evidence and uncertainty.
- It will not autonomously submit work, message teachers, or modify an LMS.
- It will not become a medical ADHD treatment system. It will provide configurable,
  low-friction planning and task-initiation support.

## 3. Definition of done

The Grade 12 release is complete when all of the following are true in a production-
shaped deployment:

- The signed iPhone app completes repeated full-length classroom recording, offline
  capture, interruption, recovery, upload, and server-verification tests without an
  unrecoverable original.
- A class can be one capture bundle containing segmented audio, timestamped bookmarks,
  photos, scans, and notes.
- Audio has usable timestamps; the configured production path has evaluated speaker
  labeling or clearly presents unlabeled speech when diarization is unavailable.
- Images and PDFs preserve page/image locators; handwriting, whiteboards, equations,
  and scanned pages have an explicit quality state instead of silently empty OCR.
- A user can create/import a term, courses, timetable, teachers, and planning preferences.
- Candidate schoolwork is extracted from recordings, photos, files, notes, and connected
  sources, with title, course, kind, due time, and exact evidence when available.
- Consequential ambiguity and source revisions go through the unified Inbox.
- The School hub has Today, Work, Classes, Courses, and Review views on iPhone, with a
  full-detail equivalent on web.
- The workload has one authoritative state per item and supports suggested, planned,
  in-progress, completed, cancelled, and superseded histories.
- The planner uses accepted deadlines, remaining effort, fixed availability, capacity,
  dependencies, and existing blocks; its proposals never overlap or cross a deadline.
- A user can start a 5-, 15-, 25-, or custom-minute work session from the next action and
  record done, blocked, skipped, or finished in one tap.
- Passive progress candidates never change completion state without sufficient policy or
  confirmation, and every accepted observation keeps provenance.
- The assistant answers the school evaluation set with valid citations and distinguishes
  evidence, inference, advice, and missing coverage.
- Notifications are idempotent, quiet-hour aware, timezone-correct, and open the exact
  relevant item.
- Owner isolation, Life Area privacy, export/deletion, backup/restore, queue monitoring,
  and cost budgets have passed their release drills.

## 4. Finished user experience

### 4.1 Before the term

The School setup flow asks for only what cannot be safely inferred:

1. Create or activate the School Life Area.
2. Set the term dates and timezone.
3. Connect an LMS and calendar if available, or add courses manually.
4. Confirm the timetable and course aliases.
5. Choose ordinary homework capacity by weekday, preferred block sizes, quiet hours,
   notification level, and whether a buffer day should be protected before deadlines.
6. Explain recording privacy and require the user to confirm that recording is permitted
   in their setting before enabling the Class shortcut.
7. Run a short microphone, photo, upload, processing, and assistant readiness test.

The setup ends on a readiness screen that reports each independent capability:

```text
Capture on this iPhone       Ready
Server preservation         Ready
Class transcription         Ready
Whiteboard/PDF processing   Ready
School context              6 courses
Assignment source           Manual + Canvas
Notifications               Ready
```

### 4.2 Before and during class

Today uses timetable, time, recent context, and optional location to suggest:

```text
Calculus 12 · Room 204 · starts in 6 min
[ Record class ] [ Open course ]
```

Recording begins immediately after an explicit tap. During recording the user can:

- add a bookmark;
- add a photo or multi-page scan to the same capture bundle;
- add a typed or dictated timestamped note;
- see local safety, available storage, and elapsed time;
- finish without waiting for upload or AI processing.

The app segments audio, commits each finalized segment to the encrypted local vault,
and displays three separate states: `Safe on this iPhone`, `Verified by server`, and
`Searchable`.

### 4.3 After class

The class detail progressively reveals:

- recording and capture-bundle status;
- transcript with timestamps and speaker labels when supported;
- photos, scans, and notes at their class timestamps;
- topics and learning objectives;
- possible assignments, tests, quizzes, and changed instructions;
- concise class recap;
- `Why does LifeLog believe this?` for every derived item.

Processing failure never hides the original. A failed page or audio window can be
retried independently and is shown in plain language.

### 4.4 Assignment intake

Candidate schoolwork is presented as:

```text
Calculus 12 — Problem Set 4
Due Fri, Sep 18 at 9:00 AM
Estimated effort: not set

Evidence: “Submit questions 1–18 before Friday's class”
Class recording · 42:16

[ Confirm ] [ Edit ] [ Not an assignment ]
```

The system should auto-organize reversible, high-confidence course/topic context. It
must use the Inbox for ambiguous course identity, ambiguous or conflicting deadlines,
new grades, source changes, and completion conflicts. Confirming a correction becomes
durable resolution evidence used by future extraction and matching.

### 4.5 Today and task initiation

Today is deliberately small:

```text
Next
English essay — outline one body paragraph
15 min · due in 4 days
[ Start ] [ Smaller step ]

Today
45 min planned · 15 min done
• English outline                 15 min
• Calculus questions 1–6          25 min
• Physics vocabulary review        5 min

At risk
Chemistry lab — effort unknown
[ Estimate together ]
```

Starting creates a work session linked to the commitment. Finishing the timer asks one
small question: `Done`, `Keep going`, `Blocked`, or `Finished assignment`. Skipping a
block replans remaining work; it does not keep duplicating overdue blocks.

`Smaller step` deterministically shortens the block and can ask the assistant to propose
one concrete starting action. Rescue mode can answer: “What is the smallest useful thing
I can do in five minutes?”

### 4.6 Assistant

There remains one assistant with optional School or course scope. It must support:

- “What exactly did my teacher say about completing the square?”
- “Show the board photo where this formula appeared.”
- “What is due this week, and which deadline is uncertain?”
- “What changed about the chemistry lab?”
- “Make a plan that fits around class and my work shift.”
- “I have 20 minutes and no motivation. What should I start?”
- “Quiz me only on what we covered in class.”
- “Which topics have weak evidence of mastery?”

Answers about the user's school life require evidence or deterministic tool results.
Page, image, class timestamp, and source-revision citations open directly at the cited
location. Practice questions cite the lesson material they were derived from and keep
answers hidden until requested.

The assistant may create a typed proposal, but a user-facing confirmation applies any
consequential change. Chat history is continuity, never personal-memory evidence.

## 5. Architecture

### 5.1 Architectural decision: shared kernel, bounded School module, narrow adapters

Do not divide the system into only `base` and `extension`. Use four explicit roles:

| Role | Owns | Must not own |
| --- | --- | --- |
| **Platform kernel** | users/owners, evidence, claims, identity, context/privacy, review, derivation lineage, source records, workflow infrastructure, retrieval authorization, and AI accounting | School vocabulary or vendor API semantics |
| **Reusable capability modules** | capture, media/document processing, commitments, work sessions, planning, notifications, search, and assistant execution | Canvas-specific fields or School-only workflow decisions |
| **School bounded module** | academic vocabulary, typed academic invariants, course/class/work/submission workflows, School UI, extraction policy, study behavior, and School evaluations | original evidence stores, a second commitment system, a second assistant, or source credentials/polling |
| **Source/delivery adapters** | external authentication, acquisition/delivery, cursors, stable external IDs and revisions, proprietary normalization, rate limits, and source diagnostics | authoritative LifeLog state, cross-source identity, planning, review policy, or domain UI |

The platform kernel and capability modules are both first-party LifeLog base code, but
the distinction prevents the kernel from accumulating School concepts. The School
module is also first-party code in the modular monolith for this release. It is a
bounded domain module, not a source extension and not a separate service/database.

This follows the useful part of domain-driven design: one universal graph is not a
substitute for a model that can enforce domain invariants. It also follows the useful
part of ports-and-adapters: Canvas, Classroom, Calendar, ActivityWatch, manual entry,
audio, and images are different inputs to the same School application ports.

### 5.2 Ownership and authority

There are three different meanings of “truth”; the implementation must not conflate
them:

1. **Observed truth:** immutable evidence and source revisions authoritatively record
   what a source, file, recording, or user statement said at that time.
2. **Current application state:** user-approved/reconciled domain aggregates represent
   LifeLog's current understanding, with links to all supporting and conflicting
   observations.
3. **Read projections:** dashboards, retrieval documents, summaries, risk scores, and
   School Today rows are disposable, rebuildable views of the first two layers.

Source records do not directly become current truth merely because an LMS supplied
them. Conversely, a materialized School dashboard is never authoritative merely
because it is convenient to query.

Use the existing base for:

- `Capture`, `CaptureArtifact`, `UploadSession`, and durable `ProcessingJob`;
- immutable `EvidenceDocument` and `EvidenceSpan`;
- `Entity`, `EntityAlias`, `Relation`, mentions, claims, and reconciliation;
- `LifeArea`, `ContextLink`, `MemoryPolicy`, and the unified Inbox;
- `Commitment`, `CommitmentProgress`, `PlanBlock`, and notifications;
- hybrid retrieval, typed assistant execution, routing, budgets, and accounting.

The School module owns typed academic facets and workflows while referencing those base
records by stable IDs. Its services are the only code allowed to enforce School-specific
commands. Adapters submit observations through a port; they never write School tables,
commitments, entities, or review items directly.

### 5.3 Module and package boundaries

Keep the present modular-monolith deployment, but establish explicit code ownership:

```text
server/app/
  models/                 shared kernel/capability tables plus school.py
  services/               shared services plus school_* application/domain services
  api/                    shared APIs plus school.py
  domains/school/         schemas, policies, recognizers, commands, queries, evaluations

server/extensions/
  com.lifelog.canvas/     Canvas adapter only
  com.lifelog.classroom/  Google Classroom adapter only
  com.lifelog.calendar/   calendar adapter only
  com.lifelog.aw/         ActivityWatch adapter only
```

The exact folders may follow the repository's existing `api -> services -> models`
convention, but dependency direction is mandatory:

```text
adapter -> versioned observation contract -> School application service
School module -> explicit base capability ports
base capability -> platform kernel
```

The School module cannot import a Canvas implementation. An adapter can import SDK
contracts but cannot import School persistence models or services. Cross-module writes
go through command services in one transaction; slower derived work is published through
the existing transactional outbox.

Do not overload the current `ExtensionManifest` with arbitrary Life Area business code.
For now, School is compiled first-party functionality. If installable Life Area packages
are added later, define a separate signed, versioned package type with explicit schema,
migration, UI, tool, permission, and uninstall contracts. A source adapter may recommend
or activate a compatible Life Area template, but it does not define the canonical School
module.

### 5.4 Versioned academic observation port

The current generic `EventEnvelope(type, data)` and manifest mappings are sufficient for
simple facts but too weak for consequential academic synchronization. Add a registry of
versioned, schema-validated observation contracts owned by the School module, for
example:

- `school.course_section.observed.v1`
- `school.meeting.observed.v1`
- `school.work.observed.v1`
- `school.submission.observed.v1`
- `school.result.observed.v1`
- `school.material.observed.v1`

Each observation includes the immutable base source record/revision, occurred/observed/
received times, source connection, external identity, explicit field presence, and
field-level provenance. Omitted, null, and deleted must remain distinguishable so a
partial API response cannot erase a known value.

Adapters translate proprietary vocabulary into these contracts. The School module
validates and reconciles them. This resembles a domain integration contract: OneRoster
and mainstream LMS APIs preserve typed distinctions among courses/classes, coursework,
submissions, line items, and results rather than reducing everything to arbitrary facts.

For School v2:

- replace direct School `commitment_mappings` with `school.work.observed` handling;
- allow deterministic connector mappings only into registered, versioned contracts;
- make academic ontology and reconciliation policy owned by the School module, not by
  whichever adapter happens to be installed;
- namespace any source-only fields and retain them in the immutable source payload;
- contract-test every adapter for pagination, replay, deletion, partial responses,
  source revisions, secret handling, throttling, and reauthentication.

### 5.5 Canonical School models and rebuildable read models

Create `server/app/models/school.py` in migration `019` (or the next available revision),
but do not describe every row as a projection. Use typed canonical facets where School
has real invariants, and separate read models for UI speed.

#### `AcademicTerm`

- owner, School Life Area, name, timezone, start/end dates;
- active state and planning defaults;
- unique owner/slug and valid date-range constraints.

#### `CourseSection`

- the actual user-specific offering in a term, not merely a generic Course label;
- owner, term, canonical Course entity, section/code, display name, color, room;
- teacher entity links, enrollment state, aliases, and archived state;
- source identity links through base source records/entities, not vendor columns;
- timetable and schoolwork always reference a section.

This intentionally preserves the standards distinction between a reusable course and a
particular class/section offered during a term.

#### `CourseMeetingPattern`

- section, weekday, local start/end time, effective dates, room/calendar identity;
- exceptions remain dated meeting observations rather than mutating history.

#### `ClassMeeting`

- owner, section, optional generic Session and Capture bundle;
- scheduled and actual start/end, status, and context confidence;
- one occurrence can aggregate recording segments, photos, scans, notes, and bookmarks;
- recap is a versioned derived summary with an evidence dependency fingerprint.

#### `AcademicWork`

- one-to-one typed facet of the authoritative generic `Commitment` aggregate;
- section and kind (`assignment`, `test`, `quiz`, `project`, `reading`, `practice`,
  `other`);
- submission method, weighting if explicitly known, rubric/result links;
- estimate range/source, difficulty, and academic dependency metadata;
- no duplicate title, due date, not-before, or completion status fields: those remain on
  `Commitment` and are changed through the School command service;
- current field claims and source-revision history remain in the claim/evidence ledger.

#### `AcademicSubmission`

- academic work, attempt identity, state, submitted/returned timestamps, attachments;
- source record, exact evidence, and whether the state is authoritative or inferred;
- append-only state history or supersession so a returned/reclaimed submission is not
  mistaken for permanent completion;
- submission may propose completion progress under policy; it does not bypass the
  generic commitment lifecycle.

This is separate from progress because Canvas, Classroom, and interoperability standards
all model coursework and learner submission/result state independently.

#### `LearningObjective`

- owner, section, unit/topic entity, description, introduced/assessed dates;
- exact supporting spans and optional assessment relationships.

#### `MasteryObservation`

- objective, observed time, method, score/value, confidence, source/evidence;
- append-only and labeled as assessment result, self-rating, practice result, or inference;
- mastery projections show uncertainty and evidence coverage.

#### Generic capability additions

- Add reusable `WorkBreakdownItem` and `WorkSession` models under the commitment/planning
  capability, not School.
- Extend `CommitmentProgress` with optional evidence span, source type/id, origin,
  confirmation state, and deduplication key.
- Extend `PlanBlock` with timezone, optional breakdown item, source plan run, and
  supersession/replan lineage.
- Add generic `PlanningProfile` and `AvailabilityWindow` because school, work, sleep,
  and appointments share capacity.
- Add capture-bundle child metadata so media/notes recorded during any long capture keep
  their parent capture and timestamp offset.

#### Rebuildable read models

Use CQRS-style projections only where the UI/query shape warrants them:

- `SchoolTodayView`
- `SchoolWorkListView`
- `CourseOverviewView`
- `ClassDetailView`
- workload risk and mastery coverage projections

They may be tables, materialized views, or query DTOs depending on measured need. They
contain no unique business truth, are versioned, show projection freshness, and can be
rebuilt from canonical state plus evidence. Start with ordinary queries/DTOs and add
persisted projections only after profiling demonstrates a need.

All owner-bearing references need application validation and owner-isolation tests. JSON
may retain source extras, but fields used for ordering, filtering, reconciliation,
authorization, or invariants must be typed columns.

### 5.6 Processing DAG

Extend the durable workflow with idempotent work units:

```text
preserve original
  -> extract page / audio-window content
  -> normalize immutable evidence spans
  -> lexical index (minimum searchable state)
  -> align timestamps / speakers / layout
  -> extract academic mentions and claims per span
  -> resolve course/topic candidates conservatively
  -> reconcile/update AcademicWork / ClassMeeting / objective state
  -> apply School context and privacy
  -> refresh rebuildable School read projections
  -> embed + rerank enrichment
  -> invalidate workload, summaries, and plan
  -> create review items or quiet notifications
```

Each page and audio window is independently retryable. Lexical search remains available
if model, embedding, or diarization stages fail. A terminal failure enters the DLQ and
appears as an actionable processing item; it never silently marks a capture ready.

### 5.7 Academic extraction contract

Add `services/academic_extraction.py` with a strict schema:

- course mentions and candidates;
- teacher, topic, unit, and learning-objective mentions;
- schoolwork kind and title;
- due/not-before time with original phrase, timezone assumption, and precision;
- explicit task instructions, required resources, submission method, estimate clues;
- test/quiz coverage and announced schedule;
- completion/submission/grade statements;
- exact evidence span and quote for every field;
- confidence per field, not only per object;
- explicit `unknown` and `conflicting` states.

Use deterministic date parsing after the model locates a date phrase. The model must not
perform timezone arithmetic or silently choose among ambiguous dates. Relative phrases
such as “next Friday” are resolved against the evidence occurrence time, local timezone,
course schedule, and configured school calendar, with the resolution recorded.

### 5.8 Course and schoolwork resolution

Resolution order:

1. stable connector external identity;
2. explicit user context or recording shortcut;
3. confirmed timetable/calendar meeting;
4. exact normalized course code/alias;
5. teacher + time + room corroboration;
6. semantic similarity as a review candidate only.

Schoolwork identity uses stable source identity first, then confirmed course plus
normalized title/type and compatible due window. Similar titles or embeddings never
auto-merge across courses. Repeated mentions corroborate the same item; changed source
revisions preserve old evidence and propose supersession.

Consequential fields use policy thresholds:

- Auto-project explicit, high-quality fields while retaining evidence.
- Send ambiguous course/deadline/completion/grade changes to Inbox.
- A trusted connector may update a field automatically only under an explicit per-source
  user policy and still retains revision history and replanning lineage.

### 5.9 Progress engine

Add `services/progress_inference.py` as a deterministic candidate generator plus bounded
model classification only where necessary.

Possible inputs:

- user-started work timers and one-tap check-ins;
- confirmed ActivityWatch windows, app titles, document paths, and relevant URLs;
- photos/scans showing work state;
- notes or voice statements such as “I finished questions one through six”;
- file revisions and explicit submission receipts;
- LMS completion/submission state;
- practice and assessment results.

Trust order:

1. explicit user completion or authoritative submission receipt;
2. deterministic timer/work-session observation;
3. explicit evidence-backed statement;
4. corroborated passive candidate;
5. weak passive signal shown only as a suggestion.

Browser time alone can add a candidate work window; it cannot mark a task complete.
Completion conflicts create one Inbox item. Accepted corrections become matching
constraints for future candidate generation.

### 5.10 Planner v2

Replace the current deadline-order/fixed-block planner with a deterministic,
versioned constraint planner. Inputs are:

- accepted commitments and deadline precision;
- estimate range and remaining confirmed/probable effort;
- work breakdown and dependencies;
- class, work, sleep/quiet, and user-blocked availability;
- accepted plan blocks and actual work sessions;
- daily capacity, preferred block sizes, transition cost, and buffer policy;
- importance/weight only when explicitly supplied;
- uncertainty and overdue/risk state.

Planner invariants:

- no overlap with fixed or accepted commitments;
- no scheduled work after the applicable deadline;
- no day above configured capacity without an explicit warning;
- preserve accepted blocks unless new facts make them impossible;
- distribute work before deadlines with configurable buffer;
- reserve slack for estimate uncertainty;
- produce an infeasibility explanation instead of an impossible schedule;
- replans supersede suggestions rather than rewriting history;
- every block has a rationale and planner/input version.

The objective should prioritize deadline feasibility and risk reduction, then minimize
context switches and plan churn. The assistant can explain or propose alternatives but
does not calculate totals itself.

### 5.11 Assistant tool additions

Add owner/policy-scoped read tools:

- `list_courses`
- `get_course_state`
- `list_schoolwork`
- `inspect_schoolwork`
- `inspect_class_meeting`
- `search_lesson_evidence`
- `list_learning_objectives`
- `inspect_mastery_evidence`
- `calculate_workload`
- `simulate_school_plan`
- `inspect_progress_candidates`
- `generate_grounded_practice`

Add typed proposal tools outside the default read-only loop:

- propose/create/edit/complete schoolwork;
- propose a work breakdown;
- propose/accept/replan blocks;
- confirm or reject progress;
- propose reminders.

The UI must display the proposal diff and evidence before applying it. Approval calls a
deterministic service; the model never writes database rows directly.

## 6. Interfaces

### 6.1 iPhone navigation

Use the intended primary structure: Today, Ask, central Capture, Inbox, and You. School
appears as a Today lens and a hub, not a separate app.

School hub:

- **Today:** next action, planned minutes, current/next class, risk, quick start;
- **Work:** assignments/tests/quizzes, grouped by due/risk/course;
- **Classes:** recordings, recaps, processing state, evidence;
- **Courses:** timetable, current unit, material, workload, objectives;
- **Review:** School-scoped projection of the unified Inbox.

Essential detail screens:

- Schoolwork: authoritative state, due date, estimate, breakdown, progress, plan,
  evidence, revision history, edit/complete.
- Class: synchronized transcript, recording playback, photos/notes/bookmarks, topics,
  extracted work, processing failures.
- Course: schedule, teacher, current topics, recent classes, open work, tests, sources.
- Focus session: timer, current small step, pause, blocked reason, finish/check-in.

Complete the class capture bundle in iOS: photos and notes added while recording must use
the same capture ID and retain audio offsets. Add Live Activity/Lock Screen controls only
after the core recording lifecycle is proven.

### 6.2 Web

Add routes for `/school`, `/school/work`, `/school/classes`, `/school/courses`, and detail
pages. Web prioritizes setup, bulk correction, transcript/document inspection, workload
editing, and planning. Both clients consume the same API and show the same authoritative
state.

### 6.3 Accessibility and language

- Full Dynamic Type, VoiceOver, keyboard navigation, contrast, and reduced-motion tests.
- Never rely on color alone for evidence or risk state.
- Use calm language: `Needs a date`, `Plan no longer fits`, `Choose what to move`.
- Avoid streaks, shame, punitive red badges, and fake urgency.
- Keep Inbox decisions answerable in one screen and usually one tap.

## 7. Source strategy

Source adapters remain narrow collectors/normalizers.

Implementation order:

1. **Calendar** for timetable and fixed availability.
2. **Canvas** if it is the actual school LMS: courses, assignments, modules, due-date
   revisions, submission state, and announcements.
3. **Google Classroom** if required by the actual school.
4. Optional school email ingestion for explicit assignment announcements.
5. ActivityWatch as weak progress/context evidence.

Do not build a broad `com.lifelog.school` connector. Each adapter emits stable external
identity, immutable revisions, observed/occurred/received times, and registered versioned
observations. Credentials use the existing encrypted per-connection secret service and
key migration.

Model the extension ecosystem as distinct package kinds rather than letting one manifest
silently accumulate every responsibility:

- **source adapter:** acquisition and normalization into registered contracts;
- **artifact source:** submits original bytes and source metadata;
- **delivery adapter:** delivers a base-owned notification/action request;
- **Life Area module:** product vocabulary, domain rules, workflows, and UI;
- **capability provider:** a replaceable implementation such as transcription or OCR.

Only the first three are supported by the current extension runtime. School is a
first-party Life Area module, and OCR/transcription providers remain base-configured
capabilities. Future installable module/provider packages need a different security and
lifecycle contract; they must not be smuggled through `source_adapter` permissions.

Current manifest-supplied `life_areas` should be treated as declarative activation hints,
not ownership of the School definition. Current source-defined ontology and direct
commitment mappings remain compatible for generic/legacy adapters, but new School
connectors target the School-owned observation contracts. Migrate existing School
mappings before tightening the extension contract.

Manual course and assignment entry must always work; the first usable release must not
depend on an LMS integration or model availability.

## 8. Notifications

Notification policy is deterministic and user configurable:

- class recording suggestion shortly before a confirmed class, never auto-record;
- processing failure only when user action is needed;
- new or changed consequential schoolwork review;
- `Next` prompt at a chosen study window;
- risk warning when the plan is infeasible or evidence changed materially;
- quiet daily preview and optional evening check-in;
- no repeated nagging after skip/block; replan first.

Delivery needs idempotency keys, quiet hours, timezone conversion, delivery receipts,
deep links, dismissal state, and per-kind throttles. In-app notification records are not
enough; iOS push/local delivery must be tested end to end.

## 9. Privacy, safety, and trust

- Keep capture, evidence, embeddings, derived school data, and AI usage owner-scoped.
- Apply Life Area privacy before retrieval and tool execution, not after generation.
- Provide per-capture `Keep local`, `Do not process`, `Exclude`, retention, export, and
  deletion controls.
- Recording setup must remind the user to follow their school/classroom rules and obtain
  any permission required in their setting.
- Treat grades, accommodations, health context, and private journals as sensitive.
- Cross-area planning may consume a privacy-approved availability constraint without
  disclosing sensitive source details in School chat.
- Redact secrets before model requests and retain provider/model/prompt/tool versions.
- Provide a visible citation trail, revision history, correction path, and processing
  status for every consequential item.

## 10. Reliability and operations

Production requires PostgreSQL/pgvector, Redis/ARQ workers, configured object storage or
durable local storage, backups, TLS, and a signed iOS build.

Instrument:

- locally safe, server verified, minimally searchable, and fully enriched latency;
- upload retry count, byte backlog, oldest local/server queue age;
- processing job age by stage, lease expiry/reclaim, DLQ count;
- audio minutes and pages processed, transcription/OCR failure and cost;
- assignment extraction/review acceptance and correction rates;
- due-date revision latency and unreviewed consequential count;
- plan feasibility, churn, accepted/skipped/completed blocks;
- assistant tool/citation failures, latency, model fallback, and per-owner budget;
- notification scheduled/delivered/opened/dismissed state.

Alerts should cover originals at risk, stuck outbox/jobs, storage pressure, repeated
provider failure, backup failure, and a growing consequential Inbox. Enrichment may
degrade; preservation and lexical indexing may not.

Run and document backup/restore, credential-key migration, storage-loss recovery, and
worker-crash drills before declaring production readiness.

## 11. Evaluation and release gates

Create a versioned, user-approved school evaluation corpus containing synthetic or
consented examples of:

- quiet and noisy class recordings, interruptions, multiple speakers, and vocabulary;
- whiteboards, handwriting, equations, diagrams, multi-page packages, and scanned PDFs;
- explicit, relative, missing, changed, and conflicting deadlines;
- duplicate announcements and similarly named work across courses;
- ActivityWatch windows, work notes, partial progress, submission, and correction;
- lesson questions, workload questions, planning requests, and missing-coverage cases.

### Required automated suites

- model/schema/migration and owner-isolation tests;
- processing DAG crash, lease, retry, idempotency, page/window fan-out, and DLQ tests;
- source revision and commitment reconciliation tests;
- planner invariant and property tests;
- retrieval/reranking/citation correctness tests;
- API contract tests for iOS and web;
- iOS vault, recording, interruption, offline upload, and UI tests;
- end-to-end Postgres/pgvector + Redis + storage tests;
- privacy scope, export, and deletion tests.

### Grade 12 release thresholds

- **Preservation:** zero unrecoverable completed segments or artifacts across the defined
  interruption/network/storage test matrix; server hashes match all uploaded originals.
- **Ownership/privacy:** zero cross-owner or disallowed-area results in the adversarial
  API, retrieval, graph, assistant, and attachment test suite.
- **Schoolwork precision:** at least 95% precision for promoted schoolwork candidates;
  lower-confidence cases go to review. Exact due-time promotion targets at least 98%
  precision; ambiguous dates are never silently promoted.
- **Recall:** at least 90% of explicit assignments in the release corpus are either
  promoted or surfaced in Inbox, with failure reasons measured by modality/source.
- **Citations:** every served personal factual clause has a valid accessible citation or
  deterministic tool marker; sampled citations support the claim and open correctly.
- **Planning:** 100% pass rate for no overlap, capacity, deadline, timezone, and
  supersession invariants; infeasible workloads are labeled rather than forced.
- **Assistant:** pass the approved question-family suite for lesson details, exact source
  lookup, workload, changes, progress, coverage, and plan simulation.
- **Operations:** backup restore, worker crash recovery, secret-key migration, provider
  outage degradation, and notification delivery drills all pass.

Thresholds must be reported by source and modality. A good average cannot hide broken
whiteboard OCR or unreliable long recordings.

## 12. Implementation sequence

Work in vertical milestones. Every milestone ends in a usable, tested product slice.

### Milestone 0 — Production baseline

**Build**

- Apply migration 018 to live PostgreSQL/pgvector and prove Redis/outbox workers.
- Establish object/storage durability, TLS, backup/restore, metrics, and model provider
  configuration.
- Build and sign the current iOS app; run capture reliability tests on the actual phone.
- Add feature flags for the School module, academic extraction, planner v2, progress
  inference, and notifications.

**Exit gate:** a recording/photo/file survives the complete local-to-searchable path in
the production-shaped environment with observable status and recovery.

### Milestone 1 — School foundation

**Build**

- Establish the shared-kernel/School-module/source-adapter dependency tests.
- Add School-owned versioned observation schemas and SDK contract fixtures.
- Migration 019 with typed School canonical facets plus generic planning/progress
  additions; begin with query DTOs rather than premature persisted read projections.
- Term/course/timetable setup APIs and owner validation.
- School Life Area template, privacy defaults, manual setup, and calendar normalization.
- School hub shell on iOS and web with empty/loading/error states.
- Read-only school query services and API schemas.

**Exit gate:** the user can configure the real term and courses and see the correct next
class and an initially empty authoritative workload on both clients.

### Milestone 2 — Complete class capture

**Build**

- Finish recording bundles: timestamped photos, scans, notes, and bookmarks.
- Prove interruption recovery, offline operation, background upload, storage warnings,
  and capture-level deletion/retention.
- Production transcription with timestamp quality state and optional diarization.
- Layout/whiteboard/handwriting processing with per-page quality and retry.
- Class detail with progressive status, synchronized evidence, playback, and retry.

**Exit gate:** a real-length mock class produces an inspectable class record containing
audio, transcript, board photo, note, exact locators, and no hidden failures.

### Milestone 3 — Trusted assignment system

**Build**

- Academic extraction schema, deterministic date resolution, section matching, and
  field-level evidence.
- School-work observation handling, canonical `AcademicWork` facet, generic Commitment
  integration, and `AcademicSubmission` state/history.
- Reconciliation for duplicate mentions, source revisions, conflicts, supersession, and
  user corrections.
- Inbox decisions for course, deadline, identity, completion, and changes.
- Work list/detail and manual add/edit/complete on iOS and web.
- Calendar/Canvas connector if available, without blocking manual workflows.

**Exit gate:** the evaluation corpus meets schoolwork/due-date thresholds and every
accepted item shows authoritative state, evidence, and revision history.

### Milestone 4 — Today, focus, and planner v2

**Build**

- PlanningProfile, availability, estimates, breakdown items, planner runs, and lineage.
- Constraint planner, workload calculation, risk/infeasibility explanations, and replan.
- Today/Next UI, 5/15/25/custom focus sessions, one-tap check-ins, smaller-step and rescue
  flows.
- Notification delivery with quiet hours, deep links, receipts, and throttling.
- Plan approval/editing on iOS and web.

**Exit gate:** confirmed assignments produce a feasible daily plan; starting, skipping,
blocking, completing, and changed deadlines all revise it correctly without duplicates.

### Milestone 5 — Conservative automatic progress

**Build**

- Provenance-bearing progress extensions and work-session model.
- ActivityWatch, photo/note/voice, file revision, and connector candidate generation.
- Matching policy, confidence/coverage explanations, quick confirmation, and correction
  learning.
- Progress timeline and remaining-estimate update flow.

**Exit gate:** passive inputs improve the workload without any test case incorrectly
marking an assignment complete, and all accepted progress remains inspectable.

### Milestone 6 — School assistant and study system

**Build**

- School/course/class/workload/mastery tools and query plans.
- Deep-linked citations to transcript time, page, image, and source revision.
- Grounded class recap, topic/objective projection, practice and quiz generation.
- Mastery observations and explicit uncertainty/coverage UI.
- Typed write proposals with deterministic approval handlers.
- Complete school question-family evaluation and cost/latency policies.

**Exit gate:** the assistant passes the approved lesson, evidence, workload, progress,
planning, practice, contradiction, and missing-data scenarios.

### Milestone 7 — Pilot and production release

**Build**

- Run a staged pilot: synthetic week, controlled real week, then normal school use.
- Daily review of capture loss, extraction misses, wrong merges, plan churn, and Inbox
  burden; fix causes rather than lowering thresholds.
- Accessibility, privacy, export/deletion, backup/restore, cost, and incident runbooks.
- Remove feature flags only after each release gate passes.

**Exit gate:** the user can rely on LifeLog as the primary school workload and memory
system for the pilot period, with no parallel list needed to compensate for known gaps.

## 13. Back-to-school cut line

If school starts before all milestones are complete, ship a deliberately narrow pilot:

1. signed iPhone capture and proven long-recording recovery;
2. manual courses and timetable;
3. class recording/photo/file processing with citations;
4. assignment candidates that always require confirmation;
5. authoritative Work list and detail view;
6. manually entered estimates and progress;
7. deterministic Today plan with simple fixed capacity;
8. assistant recall and exact evidence inspection;
9. visible processing failures and daily backup.

Do **not** present passive progress, automatic completion, mastery, or silent due-date
updates as finished in this cut. Those features become available only after their own
evaluation gates pass.

## 14. Recommended engineering ticket order

1. Production Postgres/Redis/storage + iOS signing and reliability harness.
2. Boundary tests and School-owned versioned observation contracts.
3. Migration 019: typed School facets, planning profile, and progress provenance.
4. School command/query services and API with owner/policy checks.
5. Term/course-section/timetable setup on iOS and web.
6. Capture bundle offsets and class detail.
7. Production transcription/OCR evaluation and quality states.
8. Academic extraction/date resolution fixtures.
9. Schoolwork/submission reconciliation and Inbox actions.
10. Work list/detail/manual correction and measured read projections.
11. Planner v2 invariants and workload API.
12. Today/focus/replan UX.
13. Notification delivery.
14. Progress candidate engine and confirmation UX.
15. School assistant tools and deep-linked citations.
16. Learning objectives, practice, and mastery.
17. Connector expansion based on the actual school systems.
18. Full evaluation, accessibility, privacy, recovery, and operational release drills.

The first pull request should establish the production baseline and test harness, not add
more inferred intelligence. The first new product slice should then be Milestone 1 plus
the smallest vertical part of Milestone 3: manually create one course and one assignment,
show it in School Work, and ask the assistant about its exact evidence.

## 15. Final scope control

New School work must be classified before implementation:

- owner, evidence, claims, identity, privacy, review, and workflow infrastructure ->
  platform kernel;
- reusable capture/OCR/transcription/commitment/planning/notification behavior -> base
  capability module;
- typed academic vocabulary, invariants, commands, views, and study policy -> School
  bounded module;
- Canvas, Classroom, calendar, or ActivityWatch acquisition -> narrow source adapter;
- immutable report of what a source said -> source record/evidence;
- reconciled user-approved school state -> School aggregate linked to base truth;
- dashboard/search convenience -> rebuildable read projection, added only when needed.

Reject a design if it does any of the following:

- forces School invariants into untyped JSON/EAV/graph rows;
- gives a vendor adapter authority over LifeLog commitments or identity;
- duplicates evidence, commitments, planning, or assistant memory inside School;
- treats a read projection as the only copy of business state;
- lets an extension write another module's tables directly;
- adds a generic abstraction without at least two credible consumers.

A feature is not complete because a model can generate plausible output. It is complete
when preservation, ownership, provenance, correction, failure handling, evaluation, and
the user-facing recovery path are all finished.

## 16. Research basis and alternatives considered

This boundary was reviewed against official architecture guidance, learning-system
models, and comparable extensible systems on 2026-08-30.

### Findings applied

1. **Bounded contexts should retain typed domain language.** Microsoft's domain-analysis
   and tactical DDD guidance explicitly warns against one unified model for an entire
   complex system and recommends cohesive models/invariants within bounded contexts.
   LifeLog should therefore not reduce CourseSection, AcademicWork, and Submission to
   arbitrary entity attributes merely to keep the kernel small.
2. **Ports and adapters isolate domain logic from external APIs.** AWS's hexagonal-
   architecture guidance supports placing Canvas/Classroom behind typed application
   ports so School services can be tested without vendors or storage details.
3. **Domain contracts and vendor integrations are different roles.** Home Assistant
   distinguishes integrations that define a domain contract (for example, a light) from
   integrations that expose an external product through that contract (for example,
   Hue). LifeLog's School module should define academic contracts; Canvas should adapt to
   them.
4. **Successful extensible platforms use more than one plugin type.** Moodle provides
   tailored plugin APIs for activities, repositories, authentication, enrollment,
   blocks, and other roles rather than treating all extensions alike. Open edX likewise
   provides versioned events/filters and discourages slow work in synchronous hooks.
   LifeLog should not evolve one source manifest into a universal plugin mechanism.
5. **Academic systems preserve typed resource distinctions.** Google Classroom models
   Courses, CourseWork, materials, rubrics, and StudentSubmissions separately. Canvas
   exposes courses, assignments, assignment overrides, submission types, and
   submissions. OneRoster distinguishes academic sessions, courses, classes,
   enrollments, line items, results, and resources. These distinctions carry invariants
   that a single generic Commitment or Measurement cannot safely represent.
6. **Raw learning activity remains observation, not automatic task truth.** ActivityWatch
   uses source-specific watchers/buckets with typed event payloads; xAPI and Caliper model
   learning activity as event-like records. This supports keeping ActivityWatch and
   practice events as evidence feeding a conservative progress reconciler.
7. **CQRS read models are useful but optional.** Microsoft's CQRS guidance supports
   separate query models and materialized views, while emphasizing their synchronization
   cost. School dashboards should begin as query DTOs and become persisted projections
   only after measurement, with canonical state elsewhere.

### Rejected alternatives

#### Put School in a Canvas/Classroom extension

Rejected because it binds the product to one vendor, excludes manual/audio/photo inputs,
duplicates shared capabilities, and makes cross-source reconciliation impossible.

#### Put every School concept in the generic graph

Rejected because an EAV-like universal model weakens foreign keys, constraints, command
semantics, migrations, discoverability, and reliable queries. The graph remains valuable
for cross-domain identity and relationships, not as the sole operational data model.

#### Give School a separate database, memory, planner, or assistant

Rejected because it fragments one person's truth, breaks cross-life planning/privacy,
and creates duplicate provenance and action lifecycles.

#### Treat all School tables as disposable projections

Rejected because terms, sections, schoolwork facets, submissions, and user corrections
have genuine domain invariants and command history. Only view-optimized representations
are disposable projections.

### Selected design

Use a **typed first-party School bounded module inside the modular monolith**, depending
on a small shared LifeLog kernel and reusable capabilities through explicit ports. Feed it
with narrow versioned source adapters. Store academic-specific canonical facets without
duplicating base evidence or commitment fields. Build disposable School read models from
that state only where real query measurements justify them.

Primary references:

- Microsoft domain analysis and bounded contexts:
  <https://learn.microsoft.com/en-us/azure/architecture/microservices/model/domain-analysis>
- Microsoft tactical DDD:
  <https://learn.microsoft.com/en-ca/azure/architecture/microservices/model/tactical-ddd>
- AWS hexagonal architecture:
  <https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/hexagonal-architecture.html>
- Microsoft CQRS pattern:
  <https://learn.microsoft.com/en-us/azure/architecture/patterns/cqrs>
- Home Assistant integration architecture:
  <https://developers.home-assistant.io/docs/architecture_components/>
- Moodle architecture and plugin types:
  <https://docs.moodle.org/dev/Moodle_architecture>
- Open edX extension points:
  <https://docs.openedx.org/projects/edx-platform/en/latest/concepts/extension_points.html>
- Google Classroom API resource model:
  <https://developers.google.com/workspace/classroom/reference/rest>
- Canvas Assignments API:
  <https://www.canvas.instructure.com/doc/api/assignments.html>
- 1EdTech OneRoster 1.2:
  <https://standards.1edtech.org/oneroster/specifications/standards/v1p2>
- ActivityWatch event model:
  <https://docs.activitywatch.net/en/latest/buckets-and-events.html>
- 1EdTech Caliper Analytics:
  <https://www.1edtech.org/standards/caliper>
