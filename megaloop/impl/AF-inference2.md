# Megaloop CYCLE8 IMPL AF — inference student/retiree precision

Branch `mega/impl-af`, base `a37bc28` (integration-5). Local/synthetic
only, nothing pushed. Target: sim `RESULTS-c3.md` finding 1/6 —
student and retiree matched **zero** true facets (proposed precision
0.0) while descriptive routine/place garbage ("Place DC52",
"Tue/Thu/Fri/Sun 15:39-20:00 · Place 066A · Spotify/Code · arm") was
ratified 5–6× per persona.

Note on base: this lane branches from integration-5, before AC
(precision/dedupe/label-quality). Changes are additive to the detector
layer and designed to compose with AC; integrator notes at the end.

## Root causes

1. **School/volunteer lives have no corporate anchor.** Org-role place
   anchors required ≥6 days, ≥2.5 days/week, ≥3h median dwell. A
   student's school dwell is a ~2h GPS visit; a retiree's museum
   volunteering is 2 days/week. No anchor formed, so no education /
   volunteer role ever proposed. Generic mailbox domains
   (example.org) were also eligible org anchors.
2. **Projects were single tokens.** "Coding club", "community garden",
   "archive volunteering" are phrases. Single-token detection glued
   onto activity texture (calculus, committee, playlist) or produced
   tokens label-quality gates prune; the phrase itself was never a
   candidate. Structured label fields (bank payee, chat server/channel,
   playlist) never reached inference at all — only email/calendar/AW
   titles did.
3. **Routines had no semantic label and no quality gate.**
   `label_confidence` was a flat 0.55 (exactly the label gate) for a
   descriptive string, existence cleared propose thresholds, and the
   ask budget ratified schedule+place-hash+apps garbage.
4. **People required corporate volume.** ≥4 days and (≥2 source kinds
   or ≥10 units) zeroed sparse email/calendar people.
5. **Home could become a job.** Overnight dwell counted unit *start*
   hour only; an evening unit merged through midnight wasn't
   overnight, home wasn't recognized, and the home place formed an
   employment anchor.

## Changes

`server/app/services/inference_signals.py`

- Structured label fields (`payee`, `merchant`, `channel`, `server`,
  `playlist`, `team`, `group_name`) join title tokens and stand in as
  title when none exists. They never become people/org domains.
- A named place's own words join title tokens so the GPS visit and the
  calendar entry naming the same institution can cluster. The place
  structure itself keeps its mechanical label (§3.2 unchanged).

`server/app/services/inference.py`

- **Phrase mining** (`_title_phrases`): recurring 2–3 word title
  phrases, junk-headed phrases excluded (administrative texture:
  update/weekly/payroll/payment/newsletter/shift/…; role descriptors:
  student/teacher/retired/grade/pension — org-role owns roles).
- **Phrase-first `detect_projects`**: phrase must recur ≥3 days and
  span ≥2 source kinds, carry a proper noun, or recur ≥5 days;
  activity-only phrases need a proper noun or third word; school-shaped
  phrases are left to org-role (no double proposal); co-occurring
  phrase echoes deduped by title-day overlap. Single tokens survive
  only when distinctive (proper noun in titles or path token) and
  never activity texture. `pattern_extra` carries `anchor_phrase` +
  `label_quality`; label confidence is evidence-scaled, not flat.
- **Institution place anchors** in `detect_org_roles`: a place named
  like an institution (school/secondary/elementary/university/
  college/academy/hospital/clinic/dental/museum/library/…) with ≥4
  days, ≥1.2 days/week and calendar/people/title corroboration forms
  an anchor at realistic dwell; title-linked units (email/calendar
  naming the institution) join its support. Leisure venues
  (gym/hall/cafe) deliberately excluded. Source-labelled home places
  never anchor. example.org/com/net are never org anchors (the
  `.example` TLD stays allowed — synthetic test convention).
- **`_kind_distribution` gains `project`**: volunteer/community
  vocabulary (volunteer/club/committee/choir/society/association/
  crew/archive/garden/community…) + part-week/short-dwell structure;
  school-shaped place names and student/semester vocabulary feed
  education (still keyword-capped); volunteer/retired/pension evidence
  penalizes employment. A museum archive shift is a project, a
  secondary school is education, neither is an invented job.
- **Semantic routine labels**: a recurring title phrase inside the
  cluster names the routine ("Community Choir Rehearsal · Wed
  19:00-21:00"), label confidence 0.72. No semantic anchor →
  `descriptive_only`, label confidence 0.4.
- **Quality gate**: descriptive-only candidates are capped at 0.69
  existence in `run_inference` (tentative/candidate, never proposed)
  and excluded from `surface_proposals` — they cannot consume the ask
  budget or be ratified until semantic evidence names them.
- **People**: a full-name identity recurring ≥3 days is a person
  (sparse email/calendar lives); display-name senders
  ("Maya Chen <…>") label correctly. Attendee-noise bar unchanged
  otherwise.
- **Overnight dwell** counts overlap with night hours, not start hour.
- `detect_all` drops a phrase project echoing an org-role label
  (one institution, one proposal).

## Evidence

New `server/tests/test_inference_school_retiree.py` (3 tests, names
distinct from sim personas): sparse student (2h GPS school dwell,
generic email domain, club email + chat server, Saturday tutoring
payee) gets education "Northgate Secondary" proposed, projects
"Robotics Club"/"Bright Minds…", person "Maya Chen", no employment,
no weekly/student phrase projects. Sparse retiree (museum GPS
Tue/Thu, choir/garden email+calendar+payee, pension payee) gets
projects City Museum / Community Choir / Community Garden, no
employment/education/client, no pension project, no duplicate museum,
person Anne MacLeod. Descriptive-only routine (app texture, no
semantic title) stays candidate ≤0.69 and never surfaces a card.

```
pytest tests/test_inference_school_retiree.py tests/test_inference_engine.py
# 15 passed
pytest tests/test_amendments.py tests/test_inference_wiring.py \
  tests/test_antihardcode_round2.py tests/test_megaloop_verify_c3_packs.py
# 69 passed, 1 failed initially (test_a5: .example TLD convention)
# -> reserved-domain rule narrowed to example.org/com/net; a5 passes
pytest tests/test_school.py tests/test_entity_resolution.py \
  tests/test_integration2_megaloop.py tests/test_integration3_megaloop.py \
  tests/test_integration4_megaloop.py
# 48 passed
ruff check app/services/inference.py app/services/inference_signals.py \
  tests/test_inference_school_retiree.py
# clean
```

(Experiment venv python; `uv` is not installed in this VM.) No sim
rerun in this lane (30d × 11 runs, shared VM); a c4 rerun is the real
precision/recall number. Expected direction from the mechanisms:
student role/project/people and retiree project/people facets now
form named candidates; descriptive routines no longer ratify.

## Integrator notes (merging onto AC / integration-7)

- AC's label-quality gate must credit phrase candidates
  (`pattern_extra.anchor_phrase`, multi-source/proper-noun phrase,
  `label_quality` 0.55–0.9). If it re-scores "Community Garden" as
  generic-token junk and drops it pre-persistence, c3 zero-recall
  returns for exactly these lives.
- AC's place-only org-anchor rule (calendar/people ≥3 days, non-home)
  should keep AF's institution corroboration path, or school/museum
  anchors die again at 2h dwell.
- `descriptive_only` flag + 0.69 cap + surface exclusion must survive;
  AC's weak-label tentative cap is complementary, not a substitute
  (routine label confidence here is explicitly below gate).
- AC person-identity merging (bare name ↔ email) remains needed:
  AF only lowers the full-name bar and fixes display-name labels;
  "Maya" vs "Maya Chen <maya@example.org>" are still two keys.

## Known limits

- Candidate-state structures still count as proposals in the sim
  scorer, so descriptive-only routines still cost scorer precision
  even though they can no longer be asked/ratified. Not persisting
  them at all is a product call (§ descriptive-before-semantic).
- Phrase projects can still double-claim one facet under two phrases
  when title co-occurrence is sparse (e.g. club name vs build name);
  dedupe is title-day based, not semantic.
- Institution vocabulary is English category words (capped keyword
  prior, structural evidence still required); non-English institution
  names rely on the strict dwell anchor or phrase detection.
- People in attendee lists with full names on ≥3 days can now form;
  cross-source/volume bar still applies to non-full-name identities.
