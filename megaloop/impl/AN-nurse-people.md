# Megaloop CYCLE10 IMPL AN — nurse role + people inference

Branch `mega/impl-an`, base `6304bc6` (integration-9). Local/synthetic
only, nothing pushed. Target: sim `RESULTS-c4.md` finding 2 — nurse
role F1 1.0 → **0** ("St. Mary Hospital" employment degraded to
ratified junk projects "Mary"/"Hospital", person structures gone) and
people F1 **0** for student/nurse/retiree.

## Root causes (isolated from c4 evidence, not guessed)

Only AF touched inference between c3 (`63921f0`) and c4 (`9efdba7`).
Three AF mechanisms interacted, plus two pre-existing people-source
gaps AF's tests masked with structured senders:

1. **Night-shift hospital became "home".** AF's overnight-overlap
   dwell (evening unit merged through midnight counts as overnight)
   made the hospital out-dwell home in the 22:00–05:00 window.
   Evidence: c4 home place `is_home=False`, kind `place` (c3:
   household, `is_home=True`); the hospital place/org candidates
   never persisted. `detect_org_roles` skips the home place, so no
   employment anchor formed.
2. **Sensitive screen tainted by ambient tokens.** AF put place-name
   words into unit tokens; `_candidate_sensitive_category` scanned
   every title/token in merged units, so "hospital" (Teams channel
   `hospital-announcements`, place tokens) classified person
   candidates F. Hassan / J. Whitfield as a health inference and
   suppressed them **before persistence**. The daycare place was
   health-tier via co-occurring units; the one routine that did
   persist from Teams/Discord units is `sensitive_suppressed:
   health` in c4 evidence. Reproduced detector-level: person/place
   candidates → `health`, org employment → `None`.
3. **Place-name fragments became projects.** With the org anchor
   missing, single-token projects "Mary"/"Hospital"/"Daycare"
   (proper tokens from payee/calendar/place text) formed and
   ratified. Once minted pre-org, nothing withdrew them when an
   org anchor later appeared.
4. **Student/retiree people had no structured source.** Their people
   appear only in clipped email headers (`From: Name <addr>` —
   Captures, not Events, so inference never saw them) and, for the
   student, nested Discord digest `samples[].author`. AF's sparse
   tests used structured `sender` fields, so this never showed.
5. **Distinct people deduped by unit overlap.** Two coworkers in the
   same merged units have near-identical unit sets; same-detector
   Jaccard dedupe dropped one per pass (formation depended on
   staggered nightly timing).

## Changes

`server/app/services/inference.py`

- **Home detection**: institution-named places are never the
  household candidate; a source-labelled home ("Home on …")
  recurring ≥3 days wins over raw overnight dwell. Night-shift
  dwell at a hospital is a role anchor again.
- **Sensitive screen** (`_candidate_sensitive_category` +
  sweep twin `_structure_sensitive_category`): screens the
  candidate's own identity — label + anchor (place name, project
  phrase, person forms) — not ambient merged-unit texture.
  Place/routine at a place-of-care is health-tier only when that
  place is not already a work/school/client org anchor (worker's
  hospital routine vs patient's clinic routine; label-only
  sensitive terms still suppress). Ambient titles still count for
  pattern structures (place/routine/project/org) but only for
  unconditional terms ("therapy session" at a geo cell, the
  Evilcorp-injection masking case), never conditional
  hospital/clinic words, and never against a person. Sweep
  recomputes from label+anchor instead of stored category /
  `top_tokens`, so a stored person mentioning a hospital is not
  withdrawn next run. Routine candidates now carry their modal
  `place_key` as anchor.
- **Project tokens**: institution words and named-place words are
  never single-token project identities (file-path tokens exempt).
  Org-echo project drop is punctuation-insensitive ("St Mary
  Hospital" vs "St. Mary Hospital"). Sweep withdraws an untouched
  proposed/candidate project whose anchor words are a subset of an
  org label (junk minted before the org formed); ratified rows
  untouched.
- **People**: automated/system senders (reminders/organizer/admin/
  me/deals/no-reply/…) never qualify, however often they write.
- **Dedupe**: distinct anchored identities (person, person_circle,
  org_role, place) are exempt from same-detector unit-overlap
  collapse; identity dedupe still collapses true copies.
- **Capture units**: processable owner/self note captures join
  inference as units (title = clip intent, text = clip text).
  Excluded/private, other-actor, other/unknown-subject, and
  non-self-partitioned captures stay quarantined, mirroring
  partitioned events. Claim-evidence support filters to real
  event ids (capture ids are not event FKs).

`server/app/services/inference_signals.py`

- People extraction reads nested chat-digest `samples`/`messages`
  authors, and email/calendar header lines (`From:`/`Organizer:`/
  `Attendees:`/…) in the first lines of text/body/content —
  display name when present, else address. Body mentions do not
  count; non-people sources still require an email-shaped id.

## Evidence

New `server/tests/test_inference_nurse_people.py` (names distinct
from sim personas), both failing before, passing after:

- Night-shift nurse (hospital dwell through 22:00–05:00, labelled
  home, Teams authors in `hospital-announcements`): employment
  "St. Brigid Hospital" forms, hospital is not household, both
  coworkers form as people, no "Brigid"/"Hospital" projects.
- Sparse clip/digest life: people from clipped email headers and
  Discord sample authors form; automated reminder sender and an
  excluded capture's correspondent do not.

```
pytest tests/test_inference_nurse_people.py \
  tests/test_inference_school_retiree.py tests/test_inference_engine.py \
  tests/test_inference_precision.py tests/test_inference_wiring.py \
  tests/test_amendments.py
# 49 passed (incl. therapy-clinic sensitive-off and inbound-injection)
pytest tests/test_integration7_megaloop.py \
  tests/test_megaloop_verify_c3_packs.py tests/test_antihardcode_round2.py \
  tests/test_school.py tests/test_entity_resolution.py \
  tests/test_integration2_megaloop.py tests/test_integration3_megaloop.py \
  tests/test_integration4_megaloop.py
# 101 passed
pytest tests/test_onboarding_k.py tests/test_anylife_surface.py \
  tests/test_subject_walls_y.py \
  tests/test_al_forget_residue_encrypted_export.py tests/test_captures.py
# 31 passed
ruff check app/services/inference.py app/services/inference_signals.py \
  tests/test_inference_nurse_people.py
# clean
```

(Experiment venv python; `uv` is not installed in this VM.) No sim
rerun in this lane; a c5 rerun is the real F1 number. Expected
direction: nurse employment + both Teams people form again,
student people form from clip headers + Discord handles, retiree
people from clip headers, "Mary"/"Hospital" junk projects gone.

## Known limits

- Clip-header people recur only as often as the sender is clipped
  (sim facet-update email picks a random sender ~40% of days), so
  some true people stay under the ≥3-day full-name bar. F1 should
  leave 0, not reach the 0.8 gate on this alone.
- Handle vs initial-name forms of one person ("fatima_h" vs
  "F. Hassan") are still two identities, and a person circle can
  contain both forms. Identity merging remains the AC follow-up
  AF flagged.
- Capture units also feed phrase-project/routine detection from
  clip titles (obligation subjects, newsletter). Junk-phrase gates
  cover the known shapes; c5 proposed precision is the check.
- A descriptive routine at a named clinic with no work anchor is
  health-suppressed by design (§4); if the user later ratifies
  employment there, the work-anchor exemption lets it form.
- Header `To:`/`Attendees:` lines can name the user themselves;
  no self-identity is known to the extractor, so a recurring
  self-address could form a person candidate for the ask surface
  to reject. Automated/self local-parts (`me`, `self`) are
  excluded, display-name self is not.
