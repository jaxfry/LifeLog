# DH — audience-tier held naming + attribution narrowing

Base `8e6a41d` (integration-23), branch `mega/impl-dh`, local only,
nothing pushed, synthetic only. Spec: DISEASES-privacy-silence.md
D1/D2 (+D4 surfacing consequence). Gate stays **0/20** — no sim,
no reviewers, no full suite run.

## What changed

### 1. Audience tiers (D2)
- `shared_device.held_due_signal(..., audience=...)`: default
  `broadcast` (lock screen/APNs/speaker) is count+window only, shape
  unchanged. `grant` (scoped + whole-life MCP) and `model` tiers are
  count-only/no-title; unknown audiences fail closed to count-only.
  Only `owner` (authenticated owner brief/inbox) adds `items` +
  `owner_message` with hedged lines: "might be yours: X, due Y --
  tap to decide" (post-reject: "still held: X, due Y"). Hedged
  naming asserts no ownership; silence ratifies nothing (pinned).
- Call sites wired explicitly: escalation digest + stakes push =
  `broadcast`; MCP grant brief = `grant` (plus defense-in-depth
  strip of any non-count fields in the full-brief payload);
  compact/speakable renderer stays count-only even if handed an
  owner-tier signal.
- Owner surfaces: `anylife_surface` now carries owner-tier
  `held_due`; the attribution inbox card summary names up to 3 held
  items hedged (+`owner_held_items`/`audience` payload), card title
  stays count-only. Card is owner-inbox only (not voice/grant/
  model/push kinds).
- Model packets: unchanged wall verified — unknown-lineage held
  evidence is dropped pre-egress (`unknown_lineage`).

### 2. Attribution quarantine narrowing (D1)
- **About vs belonging cues** (`textual_cues` now returns
  `other`=belonging, `about`=subject): "Call Maya", "Dentist for
  Maya", "Maya: bring forms", "Maya's appointment", "Renew Maya's
  permit" tag subject, never quarantine. Belonging cues still hold:
  greeting/addressee, self-identification, first-person sender,
  "for Robin, not for you".
- **Cue-less shared/unestablished**: ingest and sweep no longer
  quarantine cue-less items from a mailbox naming ≥2 actors or an
  unestablished source. They are the owner's, tagged
  `attribution_weak` (reason, about_label, inference_ceiling 0.69,
  seeds_personal_structure=false) — inference ceiling, not hard
  wall. Pre-DH manufactured `shared_source`/`unestablished_source`
  holds with no belonging cue release automatically on sweep.
- **Establishment**: about-names never defeat it; one belonging-
  other item no longer defeats it permanently — established at
  ≥3 owner evidence and owner ≥ 2× belonging-other evidence
  (evidence summary counts belonging ids; pre-DH summaries count
  as one defeat). Genuinely shared sources never establish.
  Establishment now only releases legacy provisional holds.
- **Retroactive sweep**: never retracts already-surfaced
  obligations (planned/in-progress linked commitment or pending
  push) on a regex — tags weak (`belonging_cue_after_surfacing`,
  `not_retracted` count). Explicit owner correction to "other"
  still retracts commitment/push/card; correction to owner
  restores. Belonging-cue legacy/shared rows not yet surfaced
  still quarantine + held-track.

### Promise walls kept
Partitions/NULL=self, no retro-widen, sealing revokes, grant
scope/TTL, egress ledger, sensitive-inference screen, silence≠
consent for identity/structure/merge/destructive, suppression
honoured in counts — untouched. Scoped grants still don't even
get the held count.

### Boundaries respected / overlaps
- Ask caps/charge machinery (DG): untouched; attribution cards
  keep existing charging. Note: fewer piles are manufactured, so
  card volume should fall without cap changes.
- Confidence .70 gates (DK): untouched, including held-due
  interpretation gate; naming predicate is audience-based only.
- Model defaults (DI), scorer (DJ): untouched.
- Sensitive lexicon (DL): untouched — sensitive held titles are
  still excluded from counting/naming on *every* tier, including
  owner, and from card naming. That is D3, DL's call; residual
  below.

## Tests (exact counts, experiment venv python -m pytest -q)
- New `test_megaloop_dh_audience_attribution.py`: **10 passed**
  (cue split; owner hedged vs broadcast/grant/model/bogus/default
  count-only; whole-life grant brief + compact no-title vs anylife
  owner naming; push + APNs payload no-title; model packet drop;
  ingest about/cue-less-shared owner; ingest cue-less
  unestablished owner; sweep release-manufactured + never-retract
  surfaced + legacy belonging still holds; establishment;
  inbox card hedged naming + silence ratifies nothing).
- Neighbours, final state: BX+CB 12 passed (in BX+CB+CO batch,
  23 passed with CO's 2 pre-fix failures; CO then **13 passed**);
  DA+integration20 **11 passed**; integration21+22+23 **27
  passed**; AZ+CZ1+integration11+15 **32 passed**; ratification
  +CI **29 passed**; subject-walls+workload+context/inbox **18
  passed**. DB/DC/DD/integration17/18/19 passed in mixed batches
  whose only failures were the DA/integration14 disease-pins
  since updated. Ruff clean on all touched files.
- Disease-pinning tests updated to DH verdicts (not deleted):
  BX cue/calendar + shared sweep, CB cue-less unestablished +
  detection sweep, CO shared-evidence/establishment pages, DA
  card summary + corroboration sweep, integration14 sweep
  retraction (now: sweep no-retract, explicit other retracts,
  owner restores).

## Residuals
- Sensitive held items remain unnamed/uncounted even for the
  owner (D3/DL). If DL narrows the lexicon scope, owner-tier
  naming here picks it up automatically via the same signal.
- `attribution_weak` tag is recorded with the §7 ceiling but
  structure-inference consumers do not yet read the capture-level
  tag (event-level shared flags already cap at 0.69); wiring the
  tag into capture-derived inference is follow-up, not a wall
  change.
- Owner brief naming rides `anylife_surface` + inbox card; there
  is no separate owner-authenticated brief compiler (brief
  compiler is grant-only by design and stays count-only).
- Sim impact unknown (housemate cue-less obligations now surface
  as owner's, hedged/provisional while unratified): needs the
  next sim/integration verdict; gate 0/20 honest.
