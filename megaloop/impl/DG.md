# DG — ask-budget removal (disease-fix lane)

Branch `mega/impl-dg`, base `8e6a41d` (integration-23), local only,
nothing pushed, synthetic only. Spec: `megaloop/DISEASES-caps.md`.
Gate honest **0/20**. No sim, no reviewers, no full suite.

Authorized shape implemented: push strict ~1/day; brief daily with
count + top item; Inbox asks **uncapped**, ranked/batched,
quality-gated; ledger = honest shown/decided accounting, never a
visibility gate.

## Removed

- **All pull caps/subcaps** (`amendments.BUDGET_CAPS` deleted): cold/
  forming/steady all/structure/commitment windows, structure daily
  cap, outstanding ≤3, shared-window partition. `budget_denial_reason`
  now denies only a second proactive **voice-wake** question/day;
  user-started voice session is pull and uncapped
  (`proposals.question_budget_reason` narrowed the same way).
- **Attribution reserve blocking** (DB/DD): structure asks surface
  beside a pending attribution card. Attribution ranks first instead.
- **Exemptions**: attribution cold exemption + max-1-outstanding
  (sequential piles each surface), named-S1 cap exemption (S1 now
  gets own card + top rank; stamps renamed `s1_named`, no
  `*_exempt` stamps minted; historical rows still read honestly).
- **Displacement** (`_displace_pending_structure_ask` deleted) and
  its rollback; legacy displaced/deferred cards clear and surface.
- **Structure reserve** (AB partition arithmetic).
- **Digest window denial**: digest is presentation batching only
  (cold 2d/forming 3d/steady 10d windows kept); joining/opening a
  digest never denies or delays. Members named, expandable.
- **Outstanding ≤3 slots**: `INBOX_PROPOSAL_CAP` deleted;
  `surface_proposals` surfaces every quality-gated proposal ranked;
  dormant asks uncapped across structures (per-structure 30d
  cooldown/snooze kept); onboarding day-1 slice of 3 deleted;
  ratification attribution truncation (3/list, legacy 1) deleted —
  genuine-first ordering kept; ask_pipeline weekly selection cap
  (`PRINCIPLES_WEEKLY_ASK_CAP`/`ask_cap`) deleted — quality stages
  (suppression, answered-by-data, lint, kind) are the gate.
- **Disruption freeze**: spec-only, never implemented; nothing to
  delete, not implemented.

## Kept / added

- **Ledger accounting**: every ask recorded before visibility,
  verdicts close rows, `ask_load_summary` cards/member_rows honest,
  phase kept as accounting label only (DB column/API unchanged).
- **Ranking** (`amendments.ask_rank_key`): attribution > named S1 >
  priority > consequential > value/confidence > oldest. Inbox API
  returns ranked top-N (`limit`) with `X-Inbox-Total` /
  `X-Inbox-Waiting` headers; digest representative = best member.
- **Brief count + top**: `inbox_review {count, top, line}` in full
  brief (+ highlight "N to review in your Inbox, top: X") and
  `{count, top}` in compact. Scope-filtered with the pending count;
  quarantined/sensitive/unratified-structure titles never named.
- **Push strict**: daily cap binds every priority (P1 preempts
  pending digest in-slot). Weekly ceiling narrowed to non-P1 in
  `attention.surface_discovery` so it can never block a named
  due-S1. Escalation digest/lead weekly accounting untouched
  (DF-pinned; see residuals).
- **Quality gates untouched**: thresholds/ceilings (DK), sensitive
  lexicon (DL), attribution quarantine (DH), scorer (DJ), model
  defaults (DI). Quarantine remains the only invisible-pending
  reason (`ask_deferred` = quarantine/legacy only).

## LOC delta

36 tracked files: +798 / −1201 (net −403). App code only:
+469 / −798 (net −329). Plus new `test_megaloop_dg_ask_budget_removal.py`.

## Tests (exact)

Targeted (rewritten cap tests + new DG tests), one run:
**108 passed** — amendments, DG, BW, AB, BR, DC, DD, DB,
integration17–21, CA, CZ2, ledger-completeness, onboarding.

Neighbours, one run: **275 passed** — attention, ratification,
ratification-CI, inference-wiring, integration2, brief
completeness/quality, context/inbox, inbox-trust, wake-brief,
AD/AP/AR/BY brief, integration12, verify-c3, integration22/23,
DA, DE, voice-oauth, DF, ownership, escalation-guard, open-loops.

Cap-defending tests rewritten to assert: uncapped ranked inbox
(top-N + waiting headers), sequential attribution piles visible,
structure unblocked, digest presentation without denial, S1
own-card, brief count+top (full+compact, structure title excluded),
push daily binds + weekly non-P1-only, voice-wake capped /
session uncapped.

Ruff on touched app files: 2 pre-existing findings only
(UP035 ask_pipeline import, SIM201 inference — both on base lines).
Tests run with sibling worktree venv python (this worktree has no
`.venv`; `uv` not on PATH here) — same requirements.

## Residuals / integration conflicts

- **Shared files touched minimally**: `mcp_server.py` (brief
  count+top), `brief_quality.py` (compact field/trim),
  `attention.py` (weekly non-P1), `inference.py` (slots/dormant),
  `inbox.py`/`api/inbox.py` (ranking/headers), `ratification.py`,
  `onboarding.py`, `proposals.py`, `ask_pipeline.py`. DH/DK/DI/DJ/DL
  lanes touching these may conflict textually; semantics are
  additive except cap deletions.
- `list_inbox` now fetches all pending before ranking/slicing
  (personal scale; charge loop over pending). If pending grows to
  thousands this needs a ranked SQL push-down.
- Escalation push weekly ceiling still binds provisional/held
  digests (DF tests pin exact weekly accounting); only
  `surface_discovery` P1 is weekly-exempt. Panel call whether
  named-S1 escalation digest should also be weekly-exempt.
- `proposal_budget.max_asks` now `null` (key kept; web reads only
  `note`). `ask_budget_deferred` bulk-accept skip label kept for
  compatibility; it now means quarantine-deferred only.
- Structure ratified >0 is **not proven** by this lane — that needs
  the next smoke on a frozen candidate. F1/ignorer named-push are
  separate lanes, unchanged.
