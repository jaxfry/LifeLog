# Megaloop CYCLE6 IMPL AC — inference precision / dedupe / labels

Branch `mega/impl-ac`, base `a37bc28` (integration-5). Local/synthetic
only, nothing pushed. Target: sim `RESULTS-c2.md` finding 3 —
14–59 structures/persona, 11–34 duplicate labels, existence confidence
saturating at 0.99–1.0 for duplicates and garbage alike, junk labels
("Playlist", "Robot", "Place DC52", person="Alder St Stop", client
"C"/"M"), proposed precision 0.07/0.36/0.36/0.18/0.23.

## Root causes (from c2 evidence JSON, not guessed)

1. **Duplicates = identity drift.** `derivation_key` hashed
   `seed_features` (top-3 tokens, modal place, top people). The same
   anchor minted a new row whenever token order or modal place flipped
   between nightly runs: Playlist×3 differing only in
   `place:`/`token:` seed entries, Alder St Stop×4, St. Mary
   Hospital×6, Acme×6.
2. **Saturation = correlated groups + inflated source union.** Every
   evidence group was computed over the same 30-min-merged units, so a
   Spotify token collected schedule+place_dwell+people+app+lexical at
   near-cap (app_domain and lexical literally identical, 0.7895), and
   `source_kinds` was the union over merged units — banking/health/
   transit riding along in the window made 7 "corroborating" kinds, so
   the single-source ceiling never bit. Logit ≈ 4.9 → 0.993.
3. **Transit stops as people.** `_people_from` treated `from`/`to` as
   people for every source; a transit trip's `from="Alder St stop"` is
   a person identifier. Circles inherited the stops.
4. **Initials as clients.** `domain_of("c. delaney")` parsed a display
   name as an org domain, minting client "C" (parent, ratified).
5. **Junk labels had no gate.** Project label confidence was a flat
   0.6/0.8, clearing the 0.55 label gate for any recurring token;
   generic tokens (playlist/notes/shift/update/site/guidelines/
   payroll) were not in `GENERIC_TOKENS`.

## Changes

`server/app/services/inference_signals.py`

- `domain_of` validates hostnames (labels + alphabetic TLD, no
  spaces): display names are never org domains.
- People extraction is source-aware: from transit/gps/banking/health/
  spotify/activitywatch/device sources only email-shaped identifiers
  count as people.
- Units carry anchor provenance (`people/token/place/domain_source_kinds`,
  `token_apps`): which source kinds/apps actually carried each anchor.
- `GENERIC_TOKENS` expanded with single-token label junk (playlist,
  notes, shift, update, site, guidelines, payroll, homework, rubric,
  student, …). A generic token may appear in a multi-word label; it
  cannot be a structure's identity.

`server/app/services/inference.py` (detector v3)

- **Stable identity.** `Candidate.identity_key` = detector + anchor
  only (place key, org domain/place, project token, person identity,
  circle member set, routine signature = place-or-app-set ×
  weekday/weekend/mixed × 3h start bucket). `derivation_key` hashes
  identity; seed features remain for suppression-overlap only.
- **Person identity without merging namesakes.** Email identity keeps
  its domain (sam@helios ≠ sam@family, A7 wall); a bare name form
  ("C. Delaney", "J. Whitfield") joins an email identity only when
  exactly one email shares its canonical local part.
- **Label-quality gate.** `label_quality()` per candidate, recorded in
  pattern with reasons. Below floor 0.35 (generic token, place-shaped
  person/circle member, single-initial org, media/texture-only token)
  the candidate is never persisted. Project quality is a
  distinctiveness score (file-path share, proper-noun capitalization
  mid-title, anchor across ≥2 source kinds, concentration, spread
  penalty) replacing flat 0.6/0.8 — "Acme"/"Museum"/"Union" clear it,
  "robot"/"rubric" topic texture does not. Quality < 0.55 caps
  existence at 0.69 (tentative only, never proposed/surfaced; places
  exempt — mechanical labels are §3.2 by design, now deduped and
  capped instead of duplicated at 0.99).
- **Calibration caps.** Unratified existence caps at 0.95
  (`EXISTENCE_CAP`); app_domain+lexical combined cap 0.8 (one texture
  signal, not two); per-detector evidence relevance (a project gets
  no people/email-domain credit, place dwell scales by modal-place
  concentration, etc.); `source_kinds` and the single-source ceiling
  now use anchor-bearing kinds, not the merged-unit union.
- **Candidate dedupe/merge.** Identity duplicates collapse to the
  best-supported copy; same-detector unit-Jaccard near-duplicates
  collapse (routine ≥0.5, others ≥0.6); a routine ≥80% contained in
  an org/project is that structure's schedule, not a second proposal;
  a project token derived from the org's own name ("Willow" inside
  Willow Creek Elementary) contained in the org is dropped.
  Overlapping project tokens prefer the proper-noun/path token
  ("Acme" over "rebrand").
- **Legacy reconciliation in `run_inference`.** Existing rows are
  grouped by identity keys (anchor fields + label fallback, incl.
  pre-v3 patterns); non-terminal duplicates become `merged` with
  `superseded_by` → keeper (ratified/ended/rejected first, then
  evidence days), claims invalidated, pending cards dismissed by the
  existing surface sweep. Candidates reuse the keeper row. Untouched
  legacy junk (generic project, stop-person, initial client) is
  withdrawn, weak labels demoted to tentative, saturated confidence
  recalibrated to the cap. User-named/ratified rows never rewritten.
  Result dict gains `merged_duplicates`.
- Place-only org anchors require calendar/people evidence on ≥3 days
  and a non-home place name: app dwell at a gym/home cluster is a
  place/routine, not education/employment ("Community Gym").

## Evidence

New `server/tests/test_inference_precision.py` (10 tests): synthetic
student/nurse/freelancer/parent/retiree personas reproducing each c2
failure (transit from/to, display-name sender, playlist/shift/site/
payroll tokens, nightly rerun with drifting evidence), asserting no
duplicate live labels, existence ≤0.95, no stop/station people, no
initial orgs, no generic proposed projects, real facet proposed
exactly once; legacy-duplicate merge + junk sweep; unit walls for
`domain_of`, caps, label gate, seed-drift identity.

Offline replay of merge+sweep over the c2 typical evidence structures
(conservative: fresh-run gates — generic/media/quality/containment —
cannot be replayed from evidence alone, and ratified junk is exempt
in replay but never forms fresh):

| Persona | Structures | → deduped | → after junk sweep | Proposed precision (approx, matched retained) |
|---|---|---|---|---|
| p1 student | 35 | 18 | 14 | 0.07 → ~0.14 |
| p2 nurse | 47 | 20 | 14 | 0.36 → ~0.62 |
| p3 freelancer | 58 | 22 | 17 | 0.36 → ~0.76 |
| p4 parent | 44 | 24 | 19 | 0.18 → ~0.32 |
| p5 retiree | 14 | 13 | 13 | 0.23 → ~0.46 |

Max existence 0.993–0.999 → capped 0.95, with relevance/texture/
anchor-source fixes pulling typical junk well below the cap and
below propose thresholds. A fresh 30d sim rerun is the real precision
number; this lane did not rerun it (30d × 11 runs, shared VM).

## Tests

```
pytest tests/test_inference_precision.py tests/test_inference_engine.py \
  tests/test_amendments.py tests/test_inference_wiring.py \
  tests/test_megaloop_verify_c3_packs.py tests/test_antihardcode_round2.py
# 92 passed
pytest tests/test_adversarial_audit_b10.py tests/test_audit_regressions.py \
  tests/test_c1_adversarial.py tests/test_connected_intelligence.py \
  tests/test_context_and_inbox.py tests/test_entity_resolution.py \
  tests/test_exit_forget_completeness.py tests/test_grant_broker_exit.py \
  tests/test_ledger_completeness_o.py tests/test_school.py
# 105 passed
ruff check app/services/inference.py app/services/inference_signals.py \
  tests/test_inference_precision.py
# clean
```

(Experiment venv python; `uv` is not installed in this VM.)

## Known limits / follow-ups

- "Place DC52"-style mechanical labels remain by design (§3.2: no
  semantic naming before ratification); they are now single, capped,
  and carried by the descriptive pattern on the card.
- Subject/topic projects with proper-noun multi-source texture
  (e.g. "Physics") can still clear the quality gate; distinguishing
  subject from project needs the model-labelling step (AMENDMENTS
  §10.4), not more lexicon.
- Routine identity is still fuzzy (place/app-set × dow × hour
  bucket); two distinct same-slot home routines merge. Within-run
  Jaccard/containment dedupe covers most near-duplicates.
- Ask-budget starvation (c2 finding 2) is untouched here; with junk
  proposals gone, the same budget now reaches real structures first
  (value ranking uses calibrated existence × label quality).
