# Megaloop CYCLE11 IMPL AQ — inference precision

Branch `mega/impl-aq`, base `694216d` (integration-10). Local/synthetic
only, nothing pushed. Target: sim `RESULTS-c5.md` finding 1 — project
F1 fell for every persona (0.31/0.33/0.67/0.5/0.4 →
0.12/0.22/0.5/0.29/0.29), structures 91 → 157 across personas,
freelancer people fp 7. North star held: infer + propose with
evidence/confidence, user ratifies, corrections stick; nothing here
asks the user to define anything, and no privacy wall was weakened
(sensitive screen untouched; model labelling is default-off and
excludes sensitive/user-named structures).

## Root causes (from c5 evidence structures, not guessed)

1. **Clip-title imperative tokens became projects.** AN's capture
   units feed phrase/token detection from obligation subjects
   ("Bring robot arm parts…", "Submit … form"). `PHRASE_JUNK_WORDS`
   filtered phrases but not the single-token path, and title-initial
   capitalization counted as proper-noun evidence, so
   Bring/Finish/Submit/Done/Prepare/Night/Morning/Monthly/Tentative
   minted as projects (10 across personas), several ratified.
2. **Texture phrases had no texture rule.** The single-token path
   rejected media/transit/banking-only anchors; the phrase path did
   not, so "Bus Ride"/"Kids Songs" (spotify), "Tim Hortons"
   (banking), "Translink Pass" (transit) scored label quality
   0.84–0.89.
3. **Single-source anchors proposed at full strength.** Capture-only
   or chat-only phrases (Ella, Soccer, Aunt Rosa, Harbour Walk,
   Designers Den, Anime Lounge) are echoes of clip subjects / channel
   names; nothing required corroboration before asking.
4. **Near-duplicates minted across nightly runs.** Routine identity
   was a time-bucket signature, so one semantic routine drifted into
   3–4 structures (Choir Practice, Bus Ride, Willow Creek Parents,
   Designers Den, Nova Team…); project containment variants
   (Community Garden / … Association) and circle permutations
   (4/persona, differing by one ambient handle) had no merge path;
   person name forms (F. Hassan / Fatima Hassan / fatima_h,
   C. Delaney / Chris Delaney, Leo Nova / Leo Park (Nova)) stayed
   separate people.
5. **No calibration or model labelling.** Confidence was hand-set
   constants; ask-ledger snapshots existed but nothing fitted them,
   and labelling was keyword logits (agency-map inversion).

## Changes

`server/app/services/inference.py` (detector v4; derivation keys
unchanged, identity keys widened)

- Single-token projects: `PHRASE_JUNK_WORDS` never an identity;
  proper-noun evidence is mid-title capitalization only (phrase
  mining too). Filename phrases ("arm main py") and RSVP texture
  ("Social Not Attending") never mine; `before/after/not` are phrase
  stopwords ("Gym Before").
- Phrase label quality: anchor kinds all texture
  (media/transit/banking/health/fitness/weather/gps) → below floor,
  never persisted — same rule the token path already had.
- Single corroborating source kind (capture-only, chat-only,
  calendar-only; texture kinds don't corroborate) caps label
  quality at 0.5, below the 0.55 label gate: persists tentative,
  never proposed/asked, promotes when a second source corroborates.
  File-path backing exempts (user-side work signal); unknown
  provenance is not capped.
- Dedupe: org echo with numeric/generic tail ("Westbrook 2027"
  beside Westbrook Secondary); project anchor containment with
  generic suffix (association/committee/team/…); routine same
  semantic phrase across buckets; routine echoing a project's phrase
  drops at 0.6 containment (was 0.8 generic).
- People identity: abbreviated forms (F. Hassan, fatima_h) and
  token-subset forms (Leo Nova ⊂ Leo Park (Nova)) join a full form
  only when exactly one matches — namesakes (Chris Delaney/Novak,
  two Mayas) never merge. Circles collapse member-set Jaccard ≥0.5
  permutations, cap 3.
- Persisted reconcile: routine semantic-phrase and person-form
  identity keys; fuzzy merge for project containment + circle
  permutations across runs. Ratified/ended/rejected/dormant rows are
  never merged away. Legacy sweep withdraws junk-token projects and
  widened org echoes (untouched proposed/candidate only).
- Calibration wiring: `surface_proposals` fits the owner's
  ask-ledger snapshots→verdicts and ranks by calibrated value;
  snapshot records fit n/Brier/ECE + calibrated scores. Ranking
  only — thresholds/state/ratification never read calibrated values.
- Labelling wiring: `run_inference`/`surface_proposals` accept an
  injected `labeller` (default None = byte-identical deterministic
  behaviour), applied only to value-gate passers about to surface.

`server/app/services/inference_calibration.py` (new, pure)

- Snapshot-fitted calibration: existence (ratified/corrected = yes)
  and label (ratified only) fitted separately; deferred/ignored
  excluded. Beta(2,2)-smoothed bins, isotonic over bins with data,
  per-kind bins only with ≥10 kind-local verdicts, identity below
  20 verdicts (no fake precision). Brier/ECE reported.

`server/app/services/structure_labelling.py` (new)

- Model-labelling interface for value-gate passers: request carries
  card-visible fields only (no titles/tokens/evidence text);
  sensitive and user-named structures excluded; result validated
  (kind allowlist, label bounds, confidence range); label +
  label_confidence refined, kind disagreement becomes card
  runner-up (user still chooses), existence/state never touched;
  any failure/timeout → deterministic fallback. No live provider
  wired: an adapter needs owner consent + cost cap first.

## Expected c5 movement (reasoning, not a sim rerun)

- Never minted: ~10 junk-token projects, 4 texture phrases,
  filename phrase, org-cohort echo.
- Tentative instead of proposed/ratified-asked: capture/chat-only
  projects (Ella, Soccer, Aunt Rosa, Harbour Walk, Grandson in
  Ottawa, Designers Den, Anime Lounge, Choir Practice) — proposed
  precision up; they remain in the record and promote on
  corroboration. Note the c5 scorer counts candidate structures as
  proposals, so measured precision moves less than ask precision.
- Volume: routine phrase variants, circle permutations, person
  forms, and containment projects merge — the largest share of the
  91→157 growth. Rough estimate 157 → ~110–120 structures.
- Recall guard: corroborated projects (Coding Club capture+discord,
  Physics Lab Report, Union Local, Portfolio, Nova Packaging,
  Community Garden, Harbourview Museum) keep full quality; people
  recall kept (forms merge, nobody dropped).

## Tests

New `server/tests/test_inference_precision_aq.py` (19 tests, names
distinct from sim personas): imperative clip tokens, texture
phrases, single-source tentative→corroborated promotion,
corroborated true project, filename phrase, org echo, containment
merge, routine phrase dedupe, routine/project echo, person forms
without namesake merges, circle permutations, persisted reconcile
(ratified untouched), calibration fit/small-sample/corrected
semantics/monotonicity, labelling gate/fake/fallback.

```
pytest tests/test_inference_precision_aq.py \
  tests/test_inference_nurse_people.py \
  tests/test_inference_school_retiree.py \
  tests/test_inference_precision.py tests/test_inference_engine.py \
  tests/test_inference_wiring.py
# 59 passed (one interim failure: "Acme Rebrand" phrase displaced the
# token project "Acme" after title-initial proper-noun tightening;
# fixed via capitalized_words in the deliverable-texture rule)
pytest tests/test_amendments.py tests/test_integration10_megaloop.py \
  tests/test_integration7_megaloop.py tests/test_antihardcode_round2.py \
  tests/test_onboarding_k.py tests/test_anylife_surface.py \
  tests/test_subject_walls_y.py
# 48 passed
ruff check app/services/inference.py \
  app/services/inference_calibration.py \
  app/services/structure_labelling.py \
  tests/test_inference_precision_aq.py
# clean
```

(Experiment venv python; `uv` is not installed in this VM.) Full
suite not run: inference + amendments/integration/anylife subsets
above are the touched surfaces.

## Risks / known limits

- Single-source cap is a recall trade: a true project named only in
  clipped email (or only in one chat) stays tentative until a second
  source kind corroborates. That is the precision/recall frontier
  c5 asked to move; a c6 sim is the check, especially retiree/student
  sparse lives (Choir Practice, Grandson/Aunt routine facets).
- Same-phrase routines at genuinely different times (morning vs
  evening choir) now merge into one routine identity; ratified rows
  are exempt, and the descriptive pattern still shows the spread.
- Circle Jaccard ≥0.5 can merge two genuinely overlapping circles;
  subset person merge can join distinct people if one name is a
  token subset of a unique other ("Leo Nova" vs "Leo Park (Nova)"
  assumed same). Unique-match guards bound both.
- Calibration needs ≥20 verdicts before it does anything; until
  then ranking is unchanged. It cannot fix label quality, only
  order asks by measured outcomes.
- Model labelling is interface + fake only. Wiring a live provider
  is a separate consent/cost/privacy decision; the request shape is
  deliberately content-minimal for that day.
- No sim rerun in this lane; c6 typical is the real F1/precision
  number. Watch project recall (single-source cap) and routine F1
  (phrase merging) as the two predicted-risk metrics.
