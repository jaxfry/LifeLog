# LifeLog Intelligence Layer

## Status

This document is the normative design for LifeLog intelligence. The interactive
assistant remains read-only apart from its explicitly authorized investigation
capability. A bounded background interpretation mode now uses Pydantic AI with
Core's evidence, claim, timeline, commitment and review services. It is enabled
by `INCREMENTAL_INTELLIGENCE_ENABLED`; disabling it retains the legacy reader and
session-timeline paths. See [INCREMENTAL_INTELLIGENCE.md](INCREMENTAL_INTELLIGENCE.md)
for the tested contract, cost measurements, and remaining limitations.

## Governing principles

The concrete product contract for rambling capture, unfinished subjects, useful
unknowns, and contextual investigation is [SITUATIONAL_MEMORY.md](SITUATIONAL_MEMORY.md).
It distinguishes the implemented reading/inspection foundation from the remaining
identity, temporal-state, and external-research milestones.

The subsequent [connected intelligence increment](CONNECTED_INTELLIGENCE.md)
adds bounded longitudinal synthesis, reviewable contextual identity, cross-batch
day episodes and quoted text investigation. Source research can run in bounded
scheduled sweeps only when a connection explicitly opts into background lookup.
It still cannot execute external actions or infer permission from source text.

1. LifeLog's evidence stores and deterministic services are authoritative. A
   model may interpret evidence and propose changes; it is never a shadow
   database or an authority merely because it produced fluent text.
2. Chat and any future background workflows must use the same owner-scoped
   tools, policies, evidence ledger, prompts, and model routing.
3. AI cost must scale with meaningful questions and information changes, not
   with raw event volume.
4. Personal claims require traceable evidence. Calculations and state changes
   use deterministic base services.
5. Every run is bounded by permitted tools, model requests, tool calls, tokens,
   time, and scope.
6. Consequential writes require an explicit policy decision or user approval.
   Interactive investigation is read-only by default.

## Interactive assistant

The bounded contextual-investigation increment is recorded in
[CONTINUITY_MILESTONE.md](CONTINUITY_MILESTONE.md). The explicitly authorized
`investigate_information_gap` tool may retain retrieved evidence through Core's
validated evidence/claim services. It cannot mutate commitments, plans, source
systems, or permissions. Other assistant tools remain read-only. This narrow
evidence-write boundary permits only the separately opted-in bounded source
lookups described in the connected intelligence contract, not general autonomy.

The assistant uses a bounded iterative tool loop rather than a fixed context
dump or one-shot tool planner:

```text
interpret question and conversation
        -> retrieve or calculate with typed LifeLog tools
        -> inspect results and refine if necessary
        -> determine evidence sufficiency and conflicts
        -> synthesize a cited answer
        -> validate citations and budgets
```

For a fresh chat question without an anchor, a lexical lookup can supply
two short originals and up to two additional matches via names in the first
original. It uses no model calls. It rechecks permissions, retains separate
dates and citations, and labels shared-name matches as candidates. These
passages never confer authority. If a provider is unavailable or the daily
budget has been reached, the assistant can return clearly labelled excerpts
as a partial answer. An exhausted daily budget stops the run before any
model request.
The model can still investigate further with its normal tools.

The model may decide that a greeting or general explanation needs no memory.
Any answer about the user's life must first inspect LifeLog evidence. A Life
Area is a privacy and relevance scope, not a separate assistant or memory.

The base tool surface is capability-oriented:

- temporal interpretation and bounded memory search;
- primary-evidence retrieval and graph inspection;
- duration and measurement aggregation;
- commitments, progress, availability, conflicts, and read-only plan simulation
  once those records carry enforceable per-user ownership;
- evidence coverage and contradiction inspection;
- separately approved proposals and actions in a later phase.

Tools enforce ownership and disclosure policy internally. The model never gets
raw SQL, unrestricted filesystem access, arbitrary server shell access, source
secrets, or unbounded query results.

The model selects retrieval intents from the full request. Planning maps
those typed intents to deterministic capabilities. The shared tools stay
available across languages and mixed requests while the budget permits.
A model can select additional tool catalogs by name from those enabled for
the run. Selection changes tool visibility only. It cannot expand data access.

The exposed interactive tools are owner-scoped memory search, typed query
planning, exact evidence inspection, accepted/conflicting claim history, entity
graph inspection, duration and measurement aggregation, period comparison,
deadlines, commitment progress, scheduling conflicts, source revision history,
and evidence coverage. The assistant may inspect deterministic plan simulations,
but mutating plan/action tools are not registered with the interactive agent.
Consequential writes remain reviewable proposals outside the read-only harness.

Search candidates are owner-filtered before lexical/vector ranking and before
graph expansion. Citation targets distinguish source evidence (`[S#]`), accepted
or historical facts (`[F#]`), and deterministic tool results (`[T#]`). Output
validation rejects unknown markers and personal factual sentences without a
supporting marker.

## Model policy

Model choice is an operator policy, not a user-facing context-window control.
LifeLog should prefer deterministic code, then a cheap capable model, and only
escalate for genuine ambiguity or difficult synthesis. Provider selection must
remain portable. Each run records the operation, provider, model, token usage,
latency, prompt/tool versions, and scope without placing secrets in traces.

The implemented router selects by role and modality: assistant, vision,
transcription, extraction, resolution, summarization, embedding, reranking, or
general. Preservation and lexical indexing do not depend on model readiness.
Fallbacks, timeouts, short circuit breaking, owner-scoped usage, cache-version
keys, and an optional daily owner budget bound interactive and enrichment work.

## Incremental background interpretation

Authorized source events, preserved notes and extracted artifact evidence record
coalesced `DirtyScope` intents in their existing database transactions. Redis is
only transport. The outbox dispatcher queues mature scopes as leased processing
jobs; no source arrival synchronously waits for an agent. Batches are bounded by
owner, privacy scope and event-time hour. Repeated mechanically equivalent watcher
signals can reuse the latest interpretation gate within that window. Original
samples and occurrence times remain available independently of model processing.

A Pydantic AI run receives bounded evidence and relevant authorized prior readings.
It may search shared memory, inspect situations, inspect a previous reading, or
retrieve an exact span. Its typed output proposes grounded observations and
provisional activities. Core validates ownership, current disclosure policy,
quotes, references, authority and task transitions. Explicit user obligations use
the existing action policy; obligations from third-party sources require Inbox
confirmation. Advertisements do not authorize attendance tasks. No tool grants
SQL, shell access, credentials, arbitrary source mutation or external research.

Long inputs are fragmented into reusable exact evidence spans. Work outside a
run's context budget is explicitly retained and scheduled. Monthly optional
ceilings defer preserved work; exhausted run limits leave inspectable failed jobs
with pending sources rather than repeating unbounded investigations. Traces are
dependency-linked and withdrawn when their source evidence is excluded or erased.

Immediate interpretation, targeted consolidation and reflection use the same
runtime and evidence contract. Consolidation/reflection can be explicitly requested
through `/api/v1/intelligence/reconsider`. Scheduled periodic LLM synthesis is a model lane (DQ): default-on
for an owner whose ratification bundle includes `memory_synthesis`
(per-lane switch and env override apply;
`AUTOMATIC_MEMORY_SYNTHESIS_ENABLED` is tri-state -- unset=auto,
true=operator force-on, false=hard-off). Unratified owners' scopes
stay pending and nothing egresses for them; caps and the sensitive
screen bind before egress like every lane.

## Cost hierarchy

Work should stop at the cheapest sufficient level:

1. store and deduplicate;
2. deterministically normalize and link;
3. index lexically;
4. batch embeddings;
5. apply deterministic mappings and calculations;
6. use a small model for classification or extraction;
7. use multi-source synthesis only for material changes or user demand;
8. use a stronger model only when ambiguity or evaluation warrants it.

Daily background budgets, minimum intervals between equivalent work, cached
dependency hashes, and automatic suspension after repeated low-value results
are prerequisites for any future background phase.

## Framework boundary

LifeLog uses Pydantic AI for typed interactive agent execution and selected
generic harness capabilities where they are useful. LifeLog owns the domain
run contract, tools, memory, policy, evidence ledger, and evaluations. Generic
agent memory must never replace the provenance-backed LifeLog memory graph.

Durability currently uses LifeLog's PostgreSQL jobs, transactional outbox and
ARQ leases. A crash retries a bounded invocation; model calls do not yet have
step-level durable replay. Pydantic AI's DBOS integration is a possible later
addition for long-running investigations, not a prerequisite for this loop.
