# Ownership completeness: restore, forget, bounded proactivity

Anti-lock-in means owning your record *revocably*: take it out, put it back,
forget pieces of it, and see (and stop) what the system does on its own.
Migration `042` adds the audit table + proactive cap (renumbered at
wave-2 integration: B4 suppressed topics took `041`; chain 040→041→042).

## Export → restore round-trip

- `GET /api/v1/account/export` — portable ZIP (existing). Now also carries
  `about_me.json` (structured declarations; `LIFE.md` is the rendering) and
  `files.json` (every original + which captures it belongs to), plus the
  fields needed to rebuild claims/commitments/steps/areas faithfully.
  Binary archive names carry the full file id, so paths are stable restore
  keys. Manifest gains a `restore` contract block.
- `POST /api/v1/account/import` (multipart `file`, ≤256 MiB upload) restores
  into a **fresh** account: life areas, captures + context links, original
  files (content-addressed, capture artifacts relinked), commitments + steps,
  memories (claims, canonical commitment relinked), About Me revisions,
  conversations + turns, and suppressed topics (`suppressions.json`,
  wave-2 integration). All ids are remapped; exported ids are never reused.
  Open commitments get fresh due reminders.
- **Never restored:** connected-app grants, tokens, passwords, secrets (none
  are in the archive). Connected apps must be re-granted — the import summary
  reports `grants_not_restored`.
- **Not restored (rebuildable):** derived projections — search documents,
  evidence spans, memory readings, embeddings. Originals + captures are the
  record; reprocessing rebuilds projections.
- Safety: manifest format and per-file SHA-256 verified before any write;
  unsafe entry names, >20k entries, >1 GiB uncompressed rejected (400);
  importing over a non-empty account refused (409), never merged/duplicated.
  Pre-restore exports (no `files.json`/`about_me.json`) import best-effort:
  originals land unlinked, About Me is absent.
- Proof: `tests/test_ownership.py::test_export_import_round_trip_into_fresh_account`
  seeds → exports → imports into a fresh user → re-exports and asserts semantic
  equality of commitments/steps/claims/captures/areas/about-me/file hashes.

## Commitment-level forget

`DELETE /api/v1/commitments/{id}` erases one commitment without touching its
source capture or sibling commitments. In one transaction it deletes the
commitment plus notifications (reminders), plan blocks, work sessions, steps,
progress, context links, memory policies, review items and search docs;
invalidates + detaches claims canonicalized into it; scrubs proactive
digest/consequence payloads mentioning it. Because brief, workload, reminders
and export all read commitments, deletion propagates to every surface at once.

Retention: the only trace is a content-free audit tombstone
(`commitment_forgotten`: old id, deletion counts, mapping-key hash — no title
or text). Capture-level erasure (`DELETE /captures/{id}`) remains the deeper
forget for the original itself.

## Proactive bound + audit

- `AttentionPolicy.proactive_daily_cap` (default **1/day**, owner-local day,
  configurable 0–50 via `GET/PUT /api/v1/attention/policy`). It bounds *new*
  proactive notifications from passive discovery (interrupt or daily digest);
  appending to today's digest is the same single action. Explicit commitment
  reminders are never capped. Over-cap findings are suppressed, not queued.
- `agent_audit_events` — content-free, queryable (`GET /api/v1/account/audit`,
  optional `?action=`): who (`actor_type` owner/agent/proactive/import +
  grant id for agents, never tokens), what (`action`, target type/id), when,
  and the evidence link (`evidence_type/id`). Recorded for: proactive
  created/appended/suppressed, suppression create/delete (pattern hash
  only, never the pattern), MCP agent writes (`lifelog_remember`,
  `lifelog_propose_action`), commitment forget, account import, revocations.
- Revoke: `POST /api/v1/account/audit/{id}/revoke` cancels + scrubs a pending
  proactive notification or dismisses a pending agent proposal. Agent
  captures revoke via capture delete; grants via grant revoke.

## Leftovers

- Restore is fresh-account only; no merge/import-into-existing.
- Derived projections need a reprocess/reindex pass after restore.
- Audit covers proactive + MCP agent writes; internal background derivation
  (note reading, reconciliation) is not yet audited as agent writes.
- No client UI for import/audit/forget yet; API contract is ready.
