# Continuity experience milestone — handoff

## Acceptance contract

The target is a complete experience: remember an anticipated subject, exclude an
unrelated package, reconnect a later explicit reference, preserve chronological
state, investigate an unknown date in an authorized source, and provide a cited
next action using the resulting dependency. No manual identity links or deadline
entries should be required. Repeat outside School with a six-month-old project.

The corpus is `server/evaluations/situations/continuity.json`. The school and home
project cases are development cases, not independently authored blind holdouts.
Future evaluation needs fresh withheld transcripts before claiming generality.

## Implemented path

- Existing conversation ingestion, exact evidence, readings and shared claims
  are used throughout. Conversations still do not create commitments.
- Grounded states and symbolic deadline dependencies are part of the reading
  contract. Observation time drives state inspection; delayed arrival does not
  replace a newer observation. Equal-time disagreements remain conflicting.
- `subject_continuity.py` assigns compatible mentions to one existing Core entity
  only for a grounded explicit reference, compatible context/type/name, accessible
  evidence, and adequate interpretation confidence. It records decisions and can
  reverse the later assignment. It does not merge established entities or learn
  global aliases. Contextual/uncertain references remain proposals.
- `investigation.py` resolves contextual date questions through explicitly enabled
  source connections. A trusted installed adapter can implement async
  `research.py:lookup(config, request)`. Results must match the requested subject
  and context, contain an exact quote, and support the ISO date in that quote.
- Lookups are bounded to three sources, three findings per source, ten seconds
  per call. Derivation runs record authorization and budgets. Unsuccessful runs
  are reused within the same hour; retained answers have a 24-hour freshness
  window and current authorization is checked before reuse.
- Findings enter ordinary evidence documents, spans and claims with source,
  retrieval time, authority and dependency lineage. Conflicting or missing
  evidence does not produce a date. Personal decisions are not investigated.
- `inspect_situation` returns chronological subject state, gap resolution, and a
  suggested next step with evidence IDs and a derived deadline. The suggestion
  does not mutate tasks or plans. The assistant uses this same tool surface.
- Source withdrawal retracts the identity derived from an explicit reference and
  preserves independently supported observations.
- Tool traces now include fact tools, including investigation. Situation output
  was compacted after a live run exhausted its synthesis budget.

These capabilities reuse PostgreSQL and the existing memory/action boundary.
There is no second agent memory, new agent hierarchy, or new database schema.

## Verification and remaining gate

Final default backend verification: **464 passed, 13 skipped** in 78.01 seconds.
Ruff and `git diff --check` passed. Live tests are opt-in and are not included
in that passing default-suite count.

`tests/test_continuity_experience.py` exercises actual conversation ingestion,
evidence, reading persistence, identity assignment, reconciliation, retrieval,
investigation and the assistant/tool dispatcher. Only model and external-source
boundaries are simulated. Both domain scenarios pass, along with missing,
conflicting, mismatched and ungrounded source results, retries, personal-choice
and owner boundaries, reversal, privacy withdrawal, and delayed arrival.

`tests/test_continuity_experience_live.py` uses the configured extraction model
and assistant with only the external source simulated. A test-initiated scoped
context review invokes investigation; this is not production background
scheduling or a live school connector. Reports include the actual assistant
responses and tool calls in `server/evaluations/situations/continuity_live/`.

Live runs demonstrated subject continuity, distractor exclusion, source lookup,
date resolution and dependency-backed next-action data. They also exposed
intermittent assistant token-budget exhaustion during synthesis. The complete
live experience has therefore **not been established as reliable**. A later
report artifact records a complete school response, but inconsistent runs must
not be presented as a dependable milestone pass. The non-school live case is
still unproven; the deterministic cross-domain case passes.

No real source connector, production scheduler, blind holdout corpus, general
ambiguous-identity resolution, or outcome-learning system was validated here.
Source authorization still requires setup. The effort saved in the controlled
scenarios is manual linking, source searching and deadline re-entry; this is not
a measured real-world time saving.

The next development session should stabilize the existing assistant's synthesis
budget and run both live scenarios before adding another subsystem. Preserve
the actual failed traces and evaluate the final response, not just stored data.
