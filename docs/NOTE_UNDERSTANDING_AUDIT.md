# Note understanding audit

Audit date: 2026-10-22. Inspected implementation: `eae44c1` plus the current
working tree.

## Verdict

The quick-capture pipeline preserves a note correctly, but it does not yet treat
a note as general personal memory. Its only interpreter is a deterministic
task/declaration scanner. It fails the requirement that a user can ramble,
correct themselves, contradict themselves, or record information unrelated to
tasks and have LifeLog notice what matters.

This is not a storage problem. The original words are kept, attributed to the
user, and made searchable before interpretation runs. The gap is that the
interpretation layer is narrow and is disconnected from the general memory,
claim, reconciliation and context systems that already exist.

## What happens today

`POST /api/v1/input` and `POST /api/v1/captures/notes` call `create_note_capture`
in `server/app/api/captures.py`. The capture is preserved first, then indexed as
a `SearchDocument`, then a `quick_intake` job calls
`interpret_quick_note` in `server/app/services/intake.py`.

That interpreter:

- reads only the first 50 lines (`intake.py`, line 112);
- recognises explicit completions, preferences, goals and decisions;
- explicitly skips lines that look like journaling, ideas, discussion or
  recollection (`intake.py`, lines 201-207);
- looks for task cues and due phrases (`_TASK`, `_DUE`, `_DATE`);
- creates a `Commitment`, a `ReviewItem`, or a `UserContext` declaration;
- never creates a `MemoryClaim`, `ClaimEvidence`, or a general observation;
- never calls an LLM;
- records `saved_memory` with the reason "No explicit task or declaration
  recognized" when nothing matches (`intake.py`, lines 316-320).

The original text is stored as an `EvidenceDocument` with an exact
`EvidenceSpan`, and the capture gets a `SearchDocument`. That part works and must
be preserved.

## Requirement check

| Requirement | Current result |
| --- | --- |
| Accept unrestricted natural language | Partly: the text is stored, but only the first 50 lines are interpreted. |
| Assume only that the user authored it | Fails: task cues are treated as obligations; most other meaning is discarded. |
| Notice potentially important information | Fails: only tasks, deadlines, completions and a few declarations are recognised. |
| Preserve uncertainty and modality | Fails outside the narrow "ambiguous task" path. "I think", "maybe", "I was wrong", and "my teacher said" are not represented as distinct readings. |
| Handle self-correction and contradiction | Mostly fails: only changed task deadlines get a correction workflow. General statements are not reconciled. |
| Update existing knowledge | Partly: commitments and `UserContext` have revision histories; general memory does not receive typed-note observations. |
| Do not turn ordinary thoughts into chores | Passes by ignoring them, not by understanding them. |
| Keep the original intact and inspectable | Passes. |
| Ground every interpretation in evidence | Passes for the preserved span; fails for interpretation because no general claims are created. |
| Treat conversation as possible evidence | Fails: `ConversationTurn` is continuity storage, not a source of evidence or claims. |
| Use deterministic code for verification and AI for interpretation | Fails: the note path is deterministic all the way; the AI reading path used for media is not connected to notes. |

## Concrete example

For a note such as:

> Ugh, I just remembered that my physics thing might be due Thursday, or wait,
> maybe that's the lab and the actual booklet is next week. Anyway, I talked to my
> teacher, and he said I could hand in the other assignment late. Oh, and I don't
> think those evening reminders are helping me. Actually, I think I'd rather start
> homework as soon as I get home. Also, I have an idea for making LifeLog remember
> which projects I've abandoned versus which ones I'm just putting aside
> temporarily.

the current system can at best produce one uncertain task and one review item.
It cannot represent the uncertain physics date, the lab/booklet distinction, the
teacher conversation, feedback on reminders, the scheduling preference, the
LifeLog idea, or the abandoned-versus-paused distinction. It preserves the text,
but it does not read it.

## What already exists and should be reused

The general machinery is present but unused by typed notes:

- `EvidenceDocument` and `EvidenceSpan` for exact, immutable provenance;
- `MemoryClaim`, `ClaimEvidence` and `FactEvidence` for attributed assertions;
- `reconciliation.py` for support, conflict, correction and review;
- `UserContext` for explicit goals, preferences and decisions;
- `ReviewItem` for consequential ambiguity;
- `DerivationRun` and `DirtyScope` for versioned reprocessing;
- `capture_hooks`, Life Areas, `MemoryPolicy` and retrieval scoping;
- `call_llm` and `model_router` for bounded model roles;
- processing jobs, workflow outbox and leases for durable background work.

The missing piece is a general note-reading pass that writes into these systems
without treating every reading as truth.

## Proposed model: readings, not extraction

One note should have:

1. **One immutable original.** The user's exact words, authorship, capture time,
   context and policy. Never rewritten.
2. **Zero or more versioned readings.** A reading is what one interpreter version
   noticed at one time. It can be wrong, incomplete, or superseded.
3. **A set of grounded observations.** Each observation contains:
   - a short statement of what was noticed;
   - the exact quote that supports it;
   - a kind (open vocabulary, not only task/deadline);
   - modality (`asserted`, `possible`, `planned`, `requested`, `inferred`,
     `uncertain`);
   - confidence;
   - status (`dormant`, `candidate`, `accepted`, `rejected`, `superseded`);
   - links to the capture and evidence span;
   - extractor and reader version.

Observation kinds should be open-ended. Initial examples: `event`, `statement`,
`belief`, `preference`, `goal`, `decision`, `intention`, `question`, `idea`,
`plan`, `commitment`, `correction`, `contradiction`, `feedback`, `relationship`,
`state`, `open_loop`. Do not force a thought into the commitment schema.

## Separation of responsibilities

- **AI** proposes observations, links ideas across notes, understands
  corrections, resolves references, and notices potentially important changes.
- **Deterministic code** validates quotes, resolves dates, enforces ownership and
  privacy, deduplicates, versions readings, and applies accepted state changes.
- **Reconciliation** decides whether a reading is new, supporting, conflicting,
  correcting or duplicate. It must not silently overwrite an earlier reading.
- **Policy** decides what is surfaced. Importance is not a model-only judgement.

Default policy should be conservative: keep everything, surface little, and
interrupt only for consequences or genuinely consequential ambiguity. Most
observations can remain dormant and searchable until they matter.

## Required modifications

### 1. Add a reading/observation record

Either extend `MemoryClaim.kind` beyond its current closed set or add a
`NoteReading`/`MemoryObservation` table. A dedicated table is the cleaner option
because it preserves open-ended kinds and the distinction between a reading and
an accepted claim.

Minimum fields: owner, capture, evidence span, kind, statement, quote, modality,
confidence, status, observed time, derivation key, extractor, reader version,
and structured data.

### 2. Add a note-reading service

`server/app/services/note_reading.py` should:

- call the extraction role through `call_llm`;
- use a schema that permits open-ended observations but requires a verbatim
  quote for every item;
- reject or downgrade anything not grounded in the note;
- persist readings idempotently by derivation key;
- never block preservation if the model is unavailable;
- be safe to rerun when the reader version changes.

### 3. Add a durable job stage

Keep `quick_intake` for explicit task/declaration handling, but add a separate
`note_reading` stage. Run it in the worker/outbox after preservation. A failed
reading must leave the capture `ready` or `partially_ready`, never lost.

### 4. Reconcile readings

Compare new observations with existing claims, commitments and `UserContext`.
Support, conflict, correction and duplicate outcomes should be recorded. Only
consequential ambiguity should create a `ReviewItem`; routine observations
should stay dormant.

### 5. Add a surfacing policy

A user-configurable policy is required: for example `off`, `digest`, or
`interrupt_for_consequences`. Life Area policy must apply before any observation
is surfaced or used in an answer.

### 6. Treat conversation as an optional source

When conversational memory is enabled, a user's turn can become evidence of what
they communicated. Assistant turns are not evidence about the user. Consent,
retraction and deletion must be explicit. The default may remain off, but the
capability must exist for the stated vision.

### 7. Reprocess without rewriting history

When the reader improves, create a new reading version and supersede the old
one. Never change the original capture or evidence span.

### 8. Test the failure modes

At minimum:

- the rambling example above produces multiple grounded observations and no
  fabricated task;
- "I think it's Thursday" remains possible/uncertain;
- "No, wait, Wednesday" withdraws the earlier certainty rather than creating
  three deadlines;
- a later correction links to the earlier statement;
- a contradiction is recorded without silently choosing a winner;
- an ordinary memory does not become a commitment;
- a 50+ line note is fully readable;
- a note with no importance yields no inbox noise;
- a chat statement can become evidence only when the policy allows it;
- reprocessing creates a new reading without altering the original.

## Non-goals

- No separate memory database or second assistant.
- No universal third-party domain plugin framework.
- No replacement of deterministic date arithmetic or permission checks with a
  model.
- No automatic taskification of every note.
- No review item for every observation.

## Open product decision

The only decision that should precede implementation is the default surfacing
policy. The recommended default is: **keep and index everything; surface only
explicitly important, consequential, or genuinely ambiguous items; provide an
optional digest rather than interrupting for ordinary thoughts.**

## Implementation status (2026-10-22)

The general reading pipeline and its shared-memory projection are implemented:

- `MemoryReading` stores one versioned, evidence-grounded interpretation with
  open-ended observation kinds, modality, attribution, confidence, coverage and
  absolute character offsets. The original capture and `EvidenceSpan` remain
  authoritative.
- `POST /api/v1/captures/notes` and the source-event note bridge queue an
  optional, durable `note_reading` job. Capture readiness no longer depends on
  optional enrichment succeeding.
- The reader processes long notes in chunks with absolute offsets and never
  silently truncates the general interpretation. The deterministic
  `quick_intake` fast path scans the full note as well.
- Every grounded observation is projected into a shared `MemoryClaim` with its
  own exact `EvidenceSpan`, `ClaimEvidence`, context and policy. Readings remain
  interpretations; claims are the shared, revisable knowledge layer.
- `quick_intake` commitments and declarations converge on the same canonical
  rows: matching reading claims link to the existing `Commitment` or
  `UserContext` as `FactEvidence` instead of creating a second task or
  preference. The fast path stays responsive without becoming a second memory
  system.
- Fuzzy quote proposals are only accepted above a `0.95` similarity threshold
  and are always resolved to an exact source substring. The model proposal is
  retained separately for audit; unresolved quotes are dropped.
- Captured text is explicitly marked untrusted data in the reader prompt. An
  embedded instruction is preserved as an observation and never executed.
- High-confidence corrections link to the earlier claim, supersede it without
  deleting it, annotate the earlier reading observation, and update the
  canonical commitment. Reported third-party deadline changes store
  `reported_by`, `user_confirmed = false`, a lower confidence, and due-history
  provenance. An older observation that arrives late cannot overwrite a newer
  applied deadline.
- Corrections/contradictions only create an inbox item when they are
  consequential or ambiguous; ordinary observations remain dormant. Explicit
  contradictions are preserved for review rather than silently choosing a
  winner.
- Reprocessed or superseded readings leave their claims as historical evidence,
  not current knowledge, so a newer reader version does not duplicate accepted
  facts.
- The test suite covers exact observation spans, claim projection, commitment
  and declaration convergence, prompt-injection handling, fuzzy resolution, a
  reported deadline correction, acknowledged low-confidence corrections,
  contradictions, late-arriving older corrections, and reading supersession.
- Interpretation confidence, evidence authority, and factual conclusion
  confidence are now stored separately. Reconciliation decisions use factual
  conclusion confidence. Reported claims are capped below direct user claims;
  a reported correction that disagrees with a verified source record is
  preserved for review rather than silently overwriting it.
- The live acceptance test has now been exercised against a real extraction
  model. The final run passed with 4 grounded observations, all expected
  concepts noticed, no invented tasks, no unsupported temporal claims, no
  duplicate commitments, and no unnecessary interruptions. See
  [`LIVE_NOTE_READING_REPORT.md`](LIVE_NOTE_READING_REPORT.md). An earlier run
  caught a wrong negative-date correction and led to a deterministic guard.
- School-core independence is repaired and covered by a fresh-process probe
  with the School package and tables unavailable, plus a composition test that
  removes School tools and hooks when the domain is disabled. Historical rows
  are retained when the domain is disabled.
- Conversation memory is implemented: user turns become evidence and claims
  through the same pipeline; assistant turns are ignored. Conversations have
  explicit `contribute` and `private` modes, and retraction/deletion invalidate
  derived claims, evidence, search projections, jobs and dependent knowledge.
  Conversation observations never create tasks, reviews or notifications. See
  [`CONVERSATION_MEMORY.md`](CONVERSATION_MEMORY.md).
- Still open: the surfacing policy (`off`, `digest`, `interrupt_for_consequences`)
  and reprocessing/backfill of older notes are not implemented.
- This is not the final architecture: it still needs adversarial and real-life
  testing with messy, unrestricted input and more than one synthetic note.
