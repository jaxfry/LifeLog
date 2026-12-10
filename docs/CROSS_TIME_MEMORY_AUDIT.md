# Cross-time memory and subject identity

Repository inspection: 2026-10-24. This audits the current working tree,
including existing uncommitted implementation work. It is an implementation
plan, not a claim that the acceptance scenarios below already pass.

Follow-up: [SITUATIONAL_MEMORY.md](SITUATIONAL_MEMORY.md) records the subsequent
implementation increment. The findings below describe the pre-change inspection;
subject mention persistence, historical reader recall, and old candidate retention
have since been addressed in that increment. Full identity/state reconciliation
remains a separate milestone.

## Architectural decision

LifeLog Core owns evidence, persistent identity, claims, permissions, and
history. Models interpret and propose; deterministic services validate and
apply changes. Keep the modular monolith, PostgreSQL, and shared memory.

Cross-time subject continuity and contextual investigation are base
**Capabilities**. Teams acquisition would be a **Source**. School is a
**Life Area** over shared memory. Neither school-specific storage nor a second
agent memory is needed for this milestone.

The immediate priority is connecting ordinary readings to durable subjects
and recovering relevant older evidence safely. The internal bounded assistant
already exists; extend that harness after establishing continuity. Defer a new
graph database, multi-agent hierarchy, background autonomy, and MCP exposure.

## Responsibilities already represented

| Responsibility | Existing implementation | Assessment |
|---|---|---|
| Original evidence and attribution | `EvidenceDocument`, `EvidenceSpan`, `ClaimEvidence`; conversation memory service | Reuse. Conversation user messages enter the common reading/claim pipeline. |
| Persistent subjects independent of tasks | `Entity`, `EntityAlias` in `models/kernel.py` | Reuse. Names are distinct from namespaced external identifiers; entities need not be commitments. |
| Unresolved mentions and candidate identity | `EntityMention`, `EntityResolutionDecision` in `models/claims.py` | Reuse, with resolution-policy and history fixes. |
| Observations with provenance and uncertainty | `MemoryReading`, `MemoryClaim`, authority/confidence fields | Reuse. Reading observations can preserve possibilities without generating tasks. |
| Temporal claims | `valid_from`, `valid_until`, `learned_at`, `invalidated_at`; reconciliation and claim-history tools | Storage exists; ordinary reading projection does not yet establish subject-linked temporal state. |
| Relationships and reversible merges | `Relation`, `EntityMerge`; `merge_entities`, `reverse_entity_merge` | Reuse. Reversing an entity merge and correcting a mention assignment are separate operations. |
| Search and evidence inspection | Retrieval service; memory search, graph, evidence, claim-history tools | Reuse. Candidate recall and unresolved-subject history need strengthening. |
| Bounded internal agent | `services/intelligence.py`, typed tools, model routing, citation ledger and usage limits | Already implemented. No replacement framework is required. |
| Derived-run lineage and invalidation | `DerivationRun`, `DerivationAttempt`, `DirtyScope`, `MemoryDependency` | Reuse as infrastructure; these do not by themselves define information-gap semantics. |
| Open questions and investigations | No dedicated lifecycle found in the inspected models/services | Define the contract after continuity; do not assume an ordinary task is the right representation. |

## Concrete gaps

### 1. Ordinary readings do not establish persistent subject identity

`ReadingObservation.entities` extracts names and types. However,
`reading_memory._claim_for_observation` constructs claims without
`subject_mention_id`, `object_mention_id`, `subject_entity_id`, or
`object_entity_id`. The general reading projection does not persist those
extracted entities as `EntityMention` records. The artifact pipeline has a
separate mention-resolution path, so the existence of a resolver does not
establish continuity for ordinary notes or conversations.

Consequently, searchable statements can survive while a subject-specific
history tool cannot connect them. `_inspect_claim_history` filters an identified
entity's claims by their subject/object entity IDs. `_same_claim_subject`
deliberately avoids treating unrelated subjectless non-commitment claims as the
same subject. Preserve that safety behavior; supply explicit subject links.

### 2. Cross-time candidate recall is constrained by recency

`note_reading._known_context` takes the latest 30 readings before applying
additional visibility filtering, with a 40-observation budget. It is bounded
context for corrections, not query-directed lifelong recall.

`entity_resolution._propose_similar_candidates` searches for eight entity hits,
but only loads the newest 100 owner/type entities into its candidate map.
Retrieved older entities are discarded when absent from that map. The final
score uses string similarity and token overlap, despite the decision method
being named `semantic_candidate`.

Load authorized retrieved IDs independently of the recent fallback. Retrieve
relevant historical readings and unresolved mentions using evidence and
context, with explicit bounds and coverage reporting. Being old must not itself
disqualify a candidate. Retrieval relevance must never authorize identity.

### 3. Exact names are currently treated as identifiers

`resolve_mention` automatically accepts a single owner/type-scoped matching
canonical name or alias and records `exact_identifier` with score 1.0. It does
not require a namespaced source identifier or contextual proof. A new worksheet
can have the same name as last month's worksheet even when only the old one is
stored.

The kernel already distinguishes external identity from names. Apply that
distinction to mention resolution. Name equality should generate a candidate;
automatic identity needs an established reference or validated strong identity
evidence. A confirmed alias also needs appropriate contextual scope before it
can safely identify every future occurrence.

Existing tests explicitly expect unique-name auto-resolution and resolution by
elimination after rejecting another candidate. Those expectations need to
change with the policy, rather than being preserved as desirable behavior.

### 4. Mention correction is weaker than entity-merge reversal

`reject_candidate` marks the whole mention rejected without clearing its
resolved entity or reprojecting linked claims. `reject_mention` clears the
mention ID but does not call `_project_resolution`. `_record_decision` returns
an existing mention/candidate/method decision without recording a changed
outcome. Thus repeated accept/reject decisions do not provide a complete
transition history through this interface.

Define candidate rejection separately from rejecting a mention. Correcting an
accepted assignment must retract its projections, invalidate dependents,
preserve evidence, and record the decision transition. Reuse existing
dependency infrastructure. Assess whether the current decision uniqueness
constraint needs a migration before promising append-only transitions.

### 5. Temporal fields are not yet a current-state policy

Reading claims retain `observed_at`, attribution, and time expressions in data,
but their constructor does not populate the claim validity interval. Merely
linking those claims to one subject will not establish whether “not received”
and “received” describe a change, a correction, or conflicting reports.

Separate observation time, asserted effective time, and arrival time. Derive
current understanding only when identity and temporal compatibility support it.
Unknown validity stays unknown. Later arrival alone must not overwrite earlier
truth; delayed evidence must not make a completed packet appear unreceived.
Conversation corrections must retain the existing prohibition on implicit
commitment changes.

## First implementation milestone

1. Ground subject references from note and conversation readings into existing
   mentions and claims. Preserve unresolved subjects, tentative ideas, and their
   exact evidence. Subject creation must not imply task creation.
2. Replace name-as-identity acceptance with strong-reference/context validation.
   Persist “possibly same,” “related but different,” and rejected candidates
   distinctly. Keep low-consequence uncertainty quiet under attention policy.
3. Retrieve older candidates and unresolved observations by relevance, applying
   ownership and disclosure policy before they enter model context. Keep
   bounded results and expose truncation.
4. Make mention reassignment and rejection consistent across claims, search,
   derived state, and decision history. Preserve originals and independent
   support during correction or retraction.
5. Expose cited subject history with explicit current-state uncertainty. Use
   temporal reconciliation rather than latest-message-wins.

Start with existing models. Introduce schema changes only for demonstrated
missing invariants, such as durable decision transitions; do not add a parallel
`Subject` table simply to rename `Entity`.

## Acceptance gate

Exercise the actual conversation-to-reading-to-claim-to-retrieval path. Tests
that manually attach all claims to an entity do not demonstrate assimilation.

| Scenario | Required result |
|---|---|
| Anticipated physics packet; chemistry “package”; physics packet half completed | Retrieve the relevant physics evidence, exclude chemistry from its identity, explain the supported transition, leave deadline unknown. |
| Acceleration worksheet and physics review packet | Related course/unit context without shared identity. |
| Identical packet names in different units or terms | No automatic identity based on the unique currently stored name. |
| Ambiguous “the packet” | Preserve searchable evidence and candidate links without silently merging or creating a task. |
| Six-month-old idea beyond 30 readings and 100 newer entities | Recover the old relevant evidence and reconsider identity. |
| Received statement arrives before an older not-received statement | Reconstruct effective history without regressing current state from ingestion order. |
| Accept, reject, then reassign a mention | Updated projections, retained originals, inspectable decision transitions, no stale accepted link. |
| Private or differently owned evidence | No candidate/context disclosure through retrieval or history. |
| Withdrawn conversation evidence | Dependent interpretations invalidated; independent supporting evidence retained. |
| Every tentative-item scenario | No unrequested confirmed commitment, reminder, or notification. |

Use deterministic integration fixtures to prove invariants, then a separate live
model evaluation with unrestricted wording to measure extraction and linking.
Report missed links, false identities, uncertainty handling, citation coverage,
and unauthorized state changes separately. A fluent final answer alone is not
proof of durable continuity.

## Following milestone: contextual investigation

Extend the existing read-only assistant with a narrow investigation contract:
question, subject/candidate references, supporting evidence, reason it matters,
resolution mode (external evidence or personal decision), authorized sources,
budgets, freshness, and stopping condition. Distinguish “not investigated,”
“no reliable answer,” “conflicting evidence,” and “resolved.”

First example: find a physics test date in authorized school records and show
which planning dependencies it could resolve. Choosing not to investigate is a
valid result. Choosing a creative format for the user is not external research.

Any retained finding must enter ordinary evidence storage with source,
retrieval time, authority, and disclosure restrictions. Persisting that finding
is a validated write boundary even when research tools themselves are read-only;
it must not silently mutate official commitments. Imported content is evidence,
never permission to invoke tools or disclose memory.

Stabilize this internal service contract before exposing it through MCP.
Background triggers remain deferred under `INTELLIGENCE_LAYER.md` until
information-delta gating, budgets, repeat suppression, and outcome evaluation
are demonstrated.

## Verification performed

Focused existing baseline, run from `server/`:

```sh
uv run pytest tests/test_entity_resolution.py tests/test_durable_intelligence.py tests/test_intelligence_upgrade.py tests/test_reading_memory.py tests/test_conversation_memory.py -q
```

Result: **65 passed in 6.59 seconds**. This is not a full-suite run, PostgreSQL
validation, a live model evaluation, or a pass of the new acceptance matrix.
No runtime code or schema changes were made by this audit.
