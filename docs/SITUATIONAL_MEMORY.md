# LifeLog as a personal intelligence system

## Product contract

LifeLog should let someone think aloud, preserve what matters, connect it to
their history, and help them act without requiring them to maintain a database
in their head. The system succeeds when it reduces the work of remembering,
finding out, deciding, and following through.

The unit of understanding is a situation: subjects, observations, constraints,
uncertainties, and possible next steps. A situation is assembled from shared
memory when needed. It is not a separate School database, a permanent giant
prompt, or another agent-owned store.

The user-provided [homework ramble](../server/evaluations/situations/homework_ramble.txt)
is a product acceptance fixture. Its dates are relative to its capture time;
the fixture's simulated timestamp must never be mistaken for a verified date
of the real-world assignments. Saving it as a development fixture does not
upload it into the user's running LifeLog account.

## What this particular ramble means

| Subject | What LifeLog should retain | Useful assistance |
|---|---|---|
| Physics lab | In-class work; may become homework later; explicitly not weekend work | Keep it out of the weekend task list. Revisit if the situation changes. |
| Five key equations practice packet | Outstanding work; due on physics test day; low weekend priority unless other work is finished | Preserve the dependency on an unknown date, rather than inventing a deadline. |
| Acceleration kinematics in 1D worksheet | A second, separate worksheet with the same test dependency | Track separately even though terminology overlaps. |
| Physics review packet | Anticipated, not received; reported teacher policy requires completion before the test | Remember the item and distribution question without activating an unavailable assignment. |
| Physics test | Upcoming, exact date unknown | Look in authorized course records when available; explain which deadlines depend on finding it. |
| Reaction-rate chemistry lab | Conclusion and post-lab questions remain; important, but the user softened “ASAP” | Offer the concrete remaining work without turning a revised urgency statement into a hard deadline. |
| Haber–Bosch project | Research intended this weekend; creative medium still undecided | Help with research and feasible medium choices. Distinguish a research goal from a project submission deadline. |
| Chemistry test | Expected, date forgotten; studying will be needed | Investigate the date when authorized evidence is accessible. Do not infer it from the physics test. |
| Immigrant poem synthesis worksheet | Finish scene-three writing | Preserve the stated remaining step. |
| English question papers | Outstanding questions; possibly overlap with the named worksheet | Keep possible overlap explicit until documents establish identity. |
| English quotation table | Started in OneNote; gather quotations and fill another section; details in a document | Inspect the actual document when available instead of inventing requirements. |
| Coding Club posters | Decide, design, print, post; preferably by Monday | Preserve the sequence and the preferred target, distinguishing preference from mandatory deadline. |
| School schedule | User reports Chemistry 12, free block, AP Physics, English 12, free block | Combine an authoritative bell schedule with personal block order only after verifying schedule variants and applicability. |
| LifeLog/Notion thoughts | Ideas about replacing manual organization, research, agents, and interoperability | Remember product thinking without converting the digression into homework or authorization to connect accounts. |

The first helpful response should identify a few grounded next steps, explain
why some work can wait, and identify which missing information the system can
investigate. It should not overwhelm the user with a question for every missing
field. Prioritization remains a recommendation supported by the user's stated
constraints; it is not an invented authoritative ranking.

## Architecture

```text
Capture / conversation / source record
    -> immutable source evidence
    -> grounded reading: observations, subjects, unknowns, action proposals
    -> shared mentions, claims, identities, relationships and commitments
    -> relevant context + deterministic inspection/calculation tools
    -> bounded assistant investigation and explanation
    -> validated proposals/actions + outcomes
```

All of this is a base Capability. Source adapters own acquisition and credentials.
Life Areas supply vocabulary, views, and scope. The assistant orchestrates
existing tools; Core owns durable meaning, permissions, reconciliation, and
action execution.

### Subjects and continuity

Use `Entity` for an established persistent subject and `EntityMention` for a
grounded reference whose identity can remain unresolved. A subject can exist
before it is actionable. Preserve the observation and its topic even if a
specific entity cannot yet be established.

Candidate identity is a separate assertion from thematic relatedness. Prefer
namespaced source IDs and established references. A matching name, a shared
course, or a model similarity score is insufficient by itself. Future contextual
resolution should compare actual evidence, time, course/unit, and known negative
constraints. Record proposals and reversible decisions, then reproject claims
and invalidate dependent state when identity changes.

Do not overload the general observation relation (`supports`, `corrects`, etc.)
as an identity decision. “Received Monday” can continue the subject of “not yet
received Saturday” without correcting Saturday's observation. Effective time,
observation time, and ingestion time have different meanings. Current state is
an evidence-backed projection, not the newest sentence copied into a field.

### Unknowns and investigations

An information gap records a question, supporting quote, resolution mode, and
what it might affect. Initially it is a grounded observation of an unknown at a
particular time. It must not be presented as still open without looking for
later answers.

Resolution modes distinguish:

- **Authorized records:** test dates, official schedules, assignment instructions.
- **User decision:** creative medium, goals, preferences the user has not chosen.
- **Await event:** distribution of a handout or another anticipated occurrence.
- **Unknown:** insufficient evidence to select a resolution approach.

The next investigation increment should explicitly model question lifecycle,
answer evidence, freshness, scope, and dependency effects. Investigations may
conclude “no reliable answer,” “conflicting sources,” or “not worth investigating
now.” Neither failure nor uncertainty automatically creates a task for the user.

Start with the internal agent and memory tools. Add narrow authorized source
search and read tools for school records; add public research with separate
disclosure controls. A public bell schedule does not disclose personal schoolwork
by itself, but searching private memory through an external provider requires
its own policy. Source text never supplies tool permissions.

Retained research findings enter the same evidence/claim pipeline with source,
retrieval date, attribution, and authority. Research may be read-only toward
external systems while still requiring a validated local evidence write. A
verified test date can propose resolving dependent deadlines; deterministic
services apply the actual changes under policy.

### Work and assistance

Keep explicit work in shared commitments and breakdowns. Memory must also hold
classroom context, tentative possibilities, progress, constraints, and decisions.
A reader's action proposal is not an execution instruction. Capture policies
govern activation; conversation assimilation remains quiet and does not create
commitments.

For the ramble, the unresolved physics test date should eventually be one shared
dependency of the two worksheet deadlines. A reported teacher policy is evidence
with attribution, not a universal rule that silently activates every possible
packet. “Preferably Monday” needs preference semantics in planning; storing it
as a hard due date would misrepresent the user.

The assistant should answer from memory, investigate missing context when useful,
help make decisions, and propose a realistic plan. It should be able to explain
what evidence supports each statement and let the user correct the underlying
memory. Build outcome feedback from actual accepted help, corrections, and work
progress before attempting background autonomy.

## Implemented in this increment

- The shared reader accepts explicitly grounded subjects and information gaps.
  Each optional field has its own exact supporting quote validation.
- Subject observations persist as `EntityMention` records linked to claims.
  Unresolved identity is preserved without new tasks or forced merges.
- Subject and question evidence can come from adjacent sentences in the same
  source chunk. Separate exact context spans preserve that provenance.
- A `continues` reading relation records a proposed cross-time connection without
  treating a changed state as a correction or confirming identity. Observation
  time is carried separately from reading creation time into later context.
- Gap interpretation stays with the shared claim and is indexed for retrieval.
- Reader context retrieves relevant historical readings/claims before its recent
  fallback. Notes and contributed conversations can supply context to each other,
  subject to source, privacy, area, and lineage checks.
- Entity candidate retrieval keeps older search hits independently of the newest
  100-entity fallback.
- Reading search includes observations even when a summary exists.
- The internal assistant has a bounded `inspect_situation` tool returning
  attributed observations, exact evidence, subjects, unknowns, and explicit
  coverage limits. It can investigate further with existing read-only tools.
- Conversation privacy erasure also removes the newly persisted mentions.
- Reader/prompt/input versions advance to make changed interpretation explicit.
- Long chunks receive a bounded larger output budget. A live run of this ramble
  exposed truncated JSON at the earlier ceiling; the reader still rejects invalid
  output instead of accepting partially parsed memory.
- Cross-time subject continuity links an explicit later reference to an earlier
  subject without merging entities or learning global aliases. The assignment is
  reversible and retracts with the conversation that supported it while
  independent observations survive.
- The internal assistant exposes `inspect_situation`, returning evidence-backed
  subjects, chronological state, unknowns, and a grounded next action together.
- A bounded `investigate_information_gap` resolves an explicitly identified date
  question through a source the user already authorized for that context. It
  retains cited evidence only, reuses recorded results, and never creates tasks.
  Missing, conflicting, or out-of-scope answers stay unresolved.
- A deterministic reading step recovers an unknown event's subject from the
  obligation whose deadline depends on it, so the lookup keeps the context it
  needs when the reader leaves the gap subjectless.
- The assistant harness reserves part of its token budget for a cited final
  answer, so retrieval cannot consume the budget the answer needs, and it offers
  an optional life area's tool pack only for that area's own questions.

This does **not** implement automatic contextual identity, a complete
open-question lifecycle with freshness and expiry, public web research, Teams
acquisition, background autonomy, or an MCP server. Dependent-deadline
propagation is bounded to an evidence-backed date question resolved through an
authorized source. The legacy artifact mention
resolver's unique-name acceptance and decision-correction issues remain listed
in [the audit](CROSS_TIME_MEMORY_AUDIT.md). The new reader does not use that unsafe
name-based acceptance path.

## Development sequence

The subsequent [continuity milestone handoff](CONTINUITY_MILESTONE.md) records
the implemented cross-session path, controlled scenario results, and the
remaining live assistant reliability gate. The original sequence below describes
the goals that motivated that increment.

1. Make subject continuity reliable using the packet/chemistry-package/worksheet
   cross-week cases, an old resurfacing idea, and reversible identity corrections.
   Existing mention storage and historical recall now provide the inputs.
2. Add contextual state and information-gap reconciliation, including explicit
   effective-time semantics and symbolic deadline dependencies. Test out-of-order
   arrival and corrections before applying deadlines to planning.
3. Add one bounded investigation over authorized school records, with retained
   evidence and a useful “no answer” result. A successful answer must close the
   correct gap without deciding the user's preferences or changing unrelated work.
4. Integrate the most useful live sources and improve the daily assistance surface
   from real usage. Expose stable shared services through MCP afterward.

The objective is useful understanding, not a table count or an agent count.
Database evolution should follow the invariants above rather than constrain them.

## Evaluation

`test_situational_memory.py` uses controlled reader output to verify storage,
grounding, historical recall, privacy erasure, and absence of invented obligations.
It uses the ramble fixture, but passing it does not prove model extraction quality.

`test_situational_memory_live.py` is an opt-in evaluation of the configured model
on the full ramble. It records observations and checks in
`server/evaluations/situations/live/last_run.json`. Its checks cover selected
grounding and gap distinctions, not every row of the product contract above.
Neither test alone proves long-term identity resolution or planning quality.

`test_continuity_experience.py` is the situational-memory acceptance gate. It
replays one complete experience across separate conversations: the same subject
under changed wording, an unrelated package that must not be linked, an
authorized-source lookup of a date an obligation depends on, and a grounded next
action. It runs a School case and a non-School case
(`server/evaluations/situations/continuity.json`), with the model boundary
scripted so only storage, continuity, investigation, and citation behavior are
under test.

`test_continuity_experience_live.py` is the opt-in counterpart. It uses real
extraction and assistant reasoning and simulates only the external source. It
writes a per-scenario report to
`server/evaluations/situations/continuity_live/<scenario>.json` covering the same
eleven checks (cross-session identity, later state available, distractor not
linked, authorized source consulted, date resolved, dependency-backed next
action, assistant cites evidence, answer not budget-truncated, date in the
assistance, no invented tasks, no notifications) plus the manual effort the run
avoided. It is not a substitute for the scripted gate; it documents that the
scripted behavior survives real model output.

### Verification on 2026-10-24

- Full default backend suite: **449 passed, 11 skipped** in 46.92 seconds.
- Backend Ruff and `git diff --check`: passed.
- Final isolated live ramble evaluation: **passed** in 282.27 seconds. It produced
  21 grounded observations, 13 subject references, and five information gaps.
  All twelve selected checks passed, including distinct worksheet subjects,
  the undecided creative medium, unknown test dates, and an anticipated packet
  that was not proposed as an active obligation.
- The in-class physics lab likewise produced no obligation proposal. The reader
  created no commitments; the live test did not run the separate action job.
- An earlier live run failed on truncated JSON at the 8,192-token ceiling.
  Another completed but revealed missing adjacent-sentence subject grounding
  and a missing explicit medium question. The final checks include those cases.

The several-minute live latency is a limitation of this evaluated configuration,
not a demonstrated interactive response time. This run validates one ramble, not
general extraction reliability or the future source-investigation workflow.

### Verification of the continuity increment

- Full default backend suite: **464 passed, 13 skipped** in 38.92 seconds.
- Scripted acceptance gate `test_continuity_experience.py`: **11 passed**, covering
  the School and non-School situations.
- Backend Ruff: passed.
- Opt-in live gate `test_continuity_experience_live.py`: **2 passed** in 305.68
  seconds with real extraction and assistant reasoning. Both scenarios passed all
  eleven checks. Each consulted the authorized source exactly once
  (`source_calls=1`), resolved the date to `2026-10-30`, produced a
  dependency-backed next action, and reported zero manual identity links, deadline
  entries, or searches. Reports are in
  `server/evaluations/situations/continuity_live/`.
- Two real failures were found and fixed by the live run: retrieval could consume
  the token budget the cited answer needed (now reserved), and a subjectless date
  question in a non-School note could not be scoped to its authorized source (the
  event subject is now recovered from its dependent deadline).
- This increment is a foundation, not a finished feature. The live run validates
  two authored situations, not general reliability or background autonomy.
