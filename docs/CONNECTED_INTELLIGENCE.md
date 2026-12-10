# Connected intelligence implementation

LifeLog's base is responsible for understanding evidence across sources and time.
These are **Capabilities**, shared by every Source and Life Area. Adapters still
own acquisition, authentication, proprietary normalization and source lookups.
There is one archive, one subject graph, one timeline and one assistant.

## Operating cycle

1. Preserve original evidence and normalize it through existing capture/source services.
2. Coalesce changes into a bounded interpretation. Recall samples every source in
   the batch, uses semantic retrieval when available, and allows successive
   search/inspection rounds. Defaults are six requests and six tool calls; token,
   cost, time, and final-answer reserves still apply. Existing environment values
   override the new defaults.
3. Persist grounded observations, including explicit preferences, goals, decisions,
   experiences, interests and relationships. External instructions cannot declare
   a personal preference. Existing deterministic action services still own tasks.
4. Connect ongoing subjects through explicit references, shared identifying URLs
   in grounded subject quotes, or an Inbox decision. Contextual proposals include
   both quotes; accepting a proposal creates reversible mention assignments.
   Rejection is retained, and established different entities are never silently merged.
5. Mature dirty scopes receive a bounded Pydantic AI synthesis. It returns reported
   observations, changes, tentative hypotheses and unresolved questions. Every item
   must quote supplied claim evidence. Hypotheses require at least two source
   identities on different dates. This checks provenance, not semantic entailment
   or proof that two source systems are independent.
6. New/late interpretations queue the affected local days for synthesis. A sweep
   every 15 minutes processes up to ten ready days after five minutes of quiet.
   The existing daily sweep remains. Daily synthesis includes cross-source claims,
   captures and timeline entries, and proposes episode membership across batches.
   Core validates IDs, prevents duplicate membership, rejects proposed groupings
   with gaps over 45 minutes, and derives time boundaries from evidence. The
   boundaries are observation envelopes, never a calculation of active duration.
7. The assistant can retrieve these interpretations and inspect underlying spans
   directly from a claim or memory-summary ID. Explicit user-context inspection
   also returns separately labeled, grounded personal observations. Home, Timeline
   and subject detail expose the resulting interpretations and evidence.

## Source research contract

An installed adapter can implement:

```python
async def lookup(config: dict, request: dict) -> list[dict]: ...
```

Core calls `research.py` through the existing trusted extension loader. Requests
contain `question`, `subject_name`, `context`, `answer_kind` (`date` or `text`) and
`limit`. No arbitrary module paths, source code, SQL, or shell are accepted.

Each finding must contain `external_key`, `text`, an exact `quote`, `subject_name`,
`context`, and `locator`. Date findings additionally contain an ISO `date`, which
must appear in the quote. Subject and context must match the requested scope.
Text findings return `evidence_found`, not `resolved`: the assistant must assess
relevance, disagreement and revisions before answering. Multiple distinct date
answers remain conflicting. Findings retain documents, spans, claims, source
lineage, freshness and searchable original text.

Connection policy example:

```json
{
  "investigation": {
    "enabled": true,
    "authority": "official",
    "contexts": ["Chemistry 12"],
    "background": true
  }
}
```

`background` is separately opt-in. The consolidation scheduler can investigate up
to five unresolved contextual questions per sweep, with at most three sources,
three findings per source and ten seconds per source call. Recent attempts are
reused for an hour; retained answers expire after 24 hours. Authorization is
checked again after I/O. No commitments, deadlines, permissions or source-system
state are changed. Questions requiring a user decision or future event are not
researched. Sources without `research.py` remain unavailable for lookup.

## Lifecycle and limits

- Synthesis has durable derivation attempts, request-level usage and exact input
  dependencies. It releases the memory lock during model I/O and rechecks source
  access before publishing. Deferred synthesis remains pending with backoff.
- Longitudinal synthesis uses at most 100 observations from 500 candidates and a
  28,000-character selection budget. It samples earlier and recent context within
  that window; it is not exhaustive lifetime analysis. Unchanged projections reuse
  their existing result. Inferred insights do not overwrite user declarations.
- Day synthesis samples at most 80 activity entries, 20 text captures and 40 claims.
  Coverage remains explicitly non-exhaustive. Episodes are stored as a projection
  in the daily summary's search metadata, leaving original timeline entries intact.
- Identity is deliberately incomplete: differently named subjects without strong
  identifiers can require review. Review is a functioning resolution path, not an
  assertion that every contextual reference now resolves automatically.
- This adds the base lookup contract, not Teams/email/device integrations. It does
  not add autonomous external actions, a continuously running agent, or prove that
  generated interpretations are correct. Models still require real-data evaluation.
- No database schema changes were required. Subsequent practical validation ran
  52 isolated checks successfully (two skipped) and one successful live-model
  multisource replay. See [the validation report](CONNECTED_INTELLIGENCE_VALIDATION.md)
  for scenarios, discovered bugs and the limits of this evidence. The
  implementation has not been deployed or applied to the live archive.

Primary code: `incremental.py`, `subject_continuity.py`, `consolidation.py`,
`memory_synthesis.py`, `investigation.py`, `summarizer.py`, and `tools.py` in
`server/app/services/`.
