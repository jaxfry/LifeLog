"""Lane AQ precision: clip-title projects, near-duplicates, calibration,
model labelling (megaloop cycle 11, sim c5 finding 1).

c5: project F1 fell for every persona after capture units fed phrase
detection from clip titles ("Bring"/"Submit"/"Night" ratified as
projects, "Bus Ride"/"Tim Hortons" from media/banking texture),
structure volume 91 -> 157 (routine signature drift, circle
permutations, person name-form variants). These synthetic units
reproduce each shape with names distinct from the sim personas and
assert precision machinery suppresses/merges them without killing
corroborated true projects.
"""

import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest

from app.models.inference import InferredStructure
from app.services.inference import (
    Candidate,
    _reconcile_duplicate_structures,
    dedupe_candidates,
    detect_all,
    detect_people,
)
from app.services.inference_calibration import (
    apply_calibration,
    fit_calibration,
)
from app.services.inference_signals import UnitFeatures
from app.services.structure_labelling import (
    LabellingResult,
    apply_labelling_result,
    labelling_request,
    run_labelling,
)

BASE = datetime(2027, 2, 1, 10, 0)  # Monday


def _unit(day_offset, title, kind, *, people=(), hour=10, duration_h=1):
    start = BASE + timedelta(days=day_offset, hours=hour - 10)
    words = [w.strip(".,").casefold() for w in title.replace("-", " ").split()]
    return UnitFeatures(
        target_type="event",
        target_id=uuid.uuid4(),
        start=start,
        end=start + timedelta(hours=duration_h),
        source_kinds={kind},
        tokens=Counter(w for w in words if len(w) >= 3),
        titles=[title],
        people=set(people),
        people_source_kinds={p: {kind} for p in people},
        token_source_kinds={w: {kind} for w in words},
    )


def _repeat(title, kind, days, **kw):
    return [_unit(d, title, kind, **kw) for d in days]


def _filler(n):
    """Background life so a phrase is not >60% of all units (glue)."""
    return [
        _unit(i % 14, f"errand {i} downtown", "activitywatch",
              hour=6 + i % 12)
        for i in range(n)
    ]


def _project_labels(units):
    return {
        c.label.casefold(): c
        for c in detect_all(units) if c.detector == "project"
    }


# ----------------------------------------------------------------------
# Clip-title / texture phrase projects
# ----------------------------------------------------------------------

def test_imperative_clip_tokens_are_not_projects():
    units = []
    units += _repeat("Bring spare batteries to robotics", "capture",
                     range(0, 12, 2))
    units += _repeat("Submit harbour survey form", "capture",
                     range(1, 13, 2))
    units += _repeat("Finish algebra problem set", "capture",
                     range(0, 12, 2), hour=14)
    units += _repeat("Night drive playlist", "sim.spotify",
                     range(14), hour=22)
    labels = _project_labels(units)
    for junk in ("bring", "submit", "finish", "night"):
        assert junk not in labels, labels.keys()


def test_texture_only_phrases_are_not_projects():
    units = []
    units += _repeat("Bus Ride Mix", "sim.spotify", range(8), hour=8)
    units += _repeat("Corner Bakery", "sim.banking", range(8), hour=12)
    units += _repeat("Transit Pass", "sim.transit", range(8), hour=7)
    labels = _project_labels(units)
    # DK: texture phrases persist as below-floor tentative candidates
    # (recoverable/auditable), never proposed or asked -- deletion
    # was the disease, not persistence.
    assert labels, "candidates must not be silently deleted"
    for candidate in labels.values():
        assert candidate.pattern_extra["label_below_floor"], candidate.label
        assert candidate.pattern_extra["label_quality"] < 0.35


def test_single_source_clip_phrase_is_tentative_until_corroborated():
    clip_only = _repeat("Harbour Walk", "capture", range(0, 12, 2)) + _filler(12)
    labels = _project_labels(clip_only)
    assert "harbour walk" in labels  # persists, can be promoted
    quality = labels["harbour walk"].pattern_extra["label_quality"]
    assert quality < 0.55, quality  # weak label: ranked low, hedged (DK)

    corroborated = clip_only + _repeat(
        "Harbour Walk planning", "activitywatch", range(1, 12, 2), hour=15)
    labels = _project_labels(corroborated)
    quality = labels["harbour walk"].pattern_extra["label_quality"]
    assert quality >= 0.55, quality


def test_corroborated_true_project_survives():
    units = []
    units += _repeat("Coding Club robot build", "capture",
                     range(0, 14, 2), hour=16)
    units += _repeat("Coding Club build night", "sim.discord",
                     range(1, 14, 2), hour=19)
    units += _filler(16)
    labels = _project_labels(units)
    assert "coding club" in labels
    assert labels["coding club"].pattern_extra["label_quality"] >= 0.55


def test_filename_phrase_is_not_a_project():
    units = _repeat("arm main py", "activitywatch", range(8), hour=20)
    units += _repeat("arm main py", "capture", range(8), hour=21)
    labels = _project_labels(units)
    assert "arm main py" not in labels, labels.keys()


# ----------------------------------------------------------------------
# Near-duplicate merge / dedupe
# ----------------------------------------------------------------------

def _candidate(detector, kind, label, units, extra):
    return Candidate(
        detector=detector, kind=kind, label=label, label_confidence=0.8,
        units=units, seed_features=set(), pattern_extra=extra,
    )


def test_org_echo_with_numeric_suffix_becomes_candidate_pair():
    # BO/BJ: similarity marks a pair for adjudication, never drops.
    units = _repeat("Northgate 2027 cohort", "capture", range(6))
    org = _candidate("org_role", "education", "Northgate Secondary",
                     units, {"place_key": "place:northgate secondary"})
    project = _candidate("project", "project", "Northgate 2027",
                         units, {"anchor_phrase": "northgate 2027"})
    kept = dedupe_candidates([org, project])
    assert [c.detector for c in kept] == ["org_role", "project"]
    assert kept[1].pattern_extra["merge_candidate"]["reason"] == \
        "org_name_echo"


def test_project_containment_generic_suffix_becomes_candidate_pair():
    strong = _repeat("Community Garden rota", "capture", range(10))
    weak = _repeat("Community Garden Association rota", "capture",
                   range(4), hour=15)
    a = _candidate("project", "project", "Community Garden", strong,
                   {"anchor_phrase": "community garden"})
    b = _candidate("project", "project", "Community Garden Association",
                   weak, {"anchor_phrase": "community garden association"})
    kept = dedupe_candidates([a, b])
    assert [c.label for c in kept] == [
        "Community Garden", "Community Garden Association"]
    assert kept[1].pattern_extra["merge_candidate"]["reason"] == \
        "project_containment"


def test_routine_same_semantic_phrase_becomes_candidate_pair():
    # BJ: Sunday-09:00 vs Wednesday-19:00 same phrase may be two
    # groups; both survive, weaker marked for adjudication.
    morning = _repeat("Choir Practice", "calendar", range(0, 10, 2), hour=9)
    evening = _repeat("Choir Practice", "calendar", range(1, 11, 2),
                      hour=19)
    r1 = _candidate("routine", "routine", "Choir Practice · Mons 9:00",
                    morning, {"semantic_phrase": "choir practice",
                              "routine_signature": "calendar|weekday|9"})
    r2 = _candidate("routine", "routine", "Choir Practice · Tues 19:00",
                    evening, {"semantic_phrase": "choir practice",
                              "routine_signature": "calendar|mixed|18"})
    kept = dedupe_candidates([r1, r2])
    assert len(kept) == 2
    assert any(c.pattern_extra.get("merge_candidate") for c in kept)


def test_routine_echoing_project_phrase_becomes_candidate_pair():
    project_units = _repeat("Portfolio Site Rebuild", "activitywatch",
                            range(10), hour=20)
    routine_units = project_units[:7] + _repeat(
        "Portfolio Site Rebuild", "activitywatch", range(20, 23), hour=20)
    project = _candidate(
        "project", "project", "Portfolio Site Rebuild", project_units,
        {"anchor_phrase": "portfolio site rebuild"})
    routine = _candidate(
        "routine", "routine", "Portfolio Site Rebuild · evenings",
        routine_units, {"semantic_phrase": "portfolio site rebuild",
                        "routine_signature": "figma|mixed|18"})
    kept = dedupe_candidates([project, routine])
    assert [c.detector for c in kept] == ["project", "routine"]
    assert kept[1].pattern_extra.get("merge_candidate")


# ----------------------------------------------------------------------
# People identity variants + circles
# ----------------------------------------------------------------------

def test_person_name_forms_merge_without_merging_namesakes():
    units = []
    forms = [
        ("f. hassan", "sim.teams"), ("fatima hassan", "capture"),
        ("fatima h", "sim.discord"),
        ("j. whitfield", "sim.teams"), ("jordan lee", "capture"),
        ("c. delaney", "sim.teams"), ("chris delaney", "capture"),
        ("chris novak", "capture"),
        ("leo nova", "sim.discord"), ("leo park (nova)", "sim.teams"),
    ]
    for i, (person, kind) in enumerate(forms):
        # Initial-form people need real volume to qualify at all.
        for d in range(10 if person == "j. whitfield" else 4):
            units.append(_unit(i * 7 + d, "chat", kind, people=[person],
                               hour=9 + i % 5))
    people = [c for c in detect_people(units) if c.detector == "person"]
    labels = sorted(c.label for c in people)
    # BO/BJ: token-subset ("leo nova" in "leo park (nova)") no
    # longer merges; both survive as a candidate pair. DO (c24):
    # initial forms are similarity too -- "F. Hassan"/"C. Delaney"
    # stay distinct candidates for a merge card, never pre-merged
    # into Fatima/Chris; namesakes stay distinct.
    assert {"F. Hassan", "Fatima Hassan", "C. Delaney",
            "Chris Delaney", "Chris Novak"} <= set(labels), labels


def test_circle_permutations_become_candidate_pairs():
    names = ["ana ruiz", "ben okafor", "cyd lam", "dee larsen"]  # not place-like
    units = []
    combos = [names[:3], [names[0], names[1], names[3]],
              [names[0], names[2], names[3]]]
    for i, combo in enumerate(combos):
        for d in range(4):
            units.append(_unit(i * 10 + d, "group chat", "sim.discord",
                               people=combo, hour=18))
    circles = [c for c in detect_people(units)
               if c.detector == "person_circle"]
    # BO: permutations survive; weaker ones are marked merge
    # candidates (capped tentative) for nightly adjudication.
    assert len(circles) == 3, [c.label for c in circles]
    marked = [c for c in circles if c.pattern_extra.get("merge_candidate")]
    assert len(marked) == 2


@pytest.mark.asyncio
async def test_reconcile_marks_persisted_near_duplicates(session, mock_user):
    # BO/BJ: persisted similarity marks candidate pairs; only exact
    # identity reconciles/merges.
    owner = mock_user.id

    def row(kind, label, detector, state, days, pattern):
        return InferredStructure(
            owner_user_id=owner, kind=kind, label=label, state=state,
            existence_confidence=0.8, label_confidence=0.8,
            pattern=pattern, evidence_day_count=days,
            derivation_key=f"aq:{uuid.uuid4().hex}", detector=detector,
        )

    rows = [
        row("project", "Community Garden", "project", "proposed", 20,
            {"anchor_phrase": "community garden"}),
        row("project", "Community Garden Association", "project",
            "candidate", 4,
            {"anchor_phrase": "community garden association"}),
        row("routine", "Choir Practice · Mons", "routine", "proposed", 12,
            {"semantic_phrase": "choir practice",
             "routine_signature": "calendar|weekday|9"}),
        row("routine", "Choir Practice · Tues", "routine", "candidate", 5,
            {"semantic_phrase": "choir practice",
             "routine_signature": "calendar|mixed|18"}),
        # Ratified rows are the user's verdict: never merged away.
        row("project", "Community Garden Committee", "project",
            "ratified", 3,
            {"anchor_phrase": "community garden committee"}),
    ]
    for r in rows:
        session.add(r)
    await session.flush()
    await _reconcile_duplicate_structures(session, rows)
    states = {r.label: r.state for r in rows}
    assert states["Community Garden"] == "proposed"
    assert states["Community Garden Association"] == "candidate"
    assert states["Choir Practice · Mons"] == "proposed"
    assert states["Choir Practice · Tues"] == "candidate"
    assert states["Community Garden Committee"] == "ratified"
    marked = {r.label for r in rows
              if (r.pattern or {}).get("merge_candidate")}
    assert marked == {"Community Garden Association",
                      "Choir Practice · Tues"}


# ----------------------------------------------------------------------
# Snapshot-fitted calibration
# ----------------------------------------------------------------------

def _entries(n_ratified, n_rejected, n_corrected=0, p=0.85, kind="project"):
    out = []
    for verdict, n in (("ratified", n_ratified), ("rejected", n_rejected),
                       ("corrected", n_corrected)):
        for _ in range(n):
            out.append({
                "verdict": verdict,
                "snapshot": {
                    "existence_confidence": p, "label_confidence": p,
                    "kind": kind, "detector": "project",
                },
            })
    return out


def test_calibration_fits_snapshot_verdicts():
    # Asked at 0.85, ratified half the time: calibrated p must drop.
    fit = fit_calibration(_entries(15, 15))
    assert fit.n == 30
    calibrated = apply_calibration(0.85, fit, kind="project")
    assert 0.35 < calibrated < 0.65, calibrated
    assert fit.brier is not None and fit.ece is not None


def test_calibration_small_sample_is_identity():
    fit = fit_calibration(_entries(2, 1))
    assert apply_calibration(0.85, fit, kind="project") == 0.85


def test_calibration_corrected_is_existence_yes_label_no():
    fit = fit_calibration(_entries(0, 0, n_corrected=30))
    assert apply_calibration(0.85, fit, kind="project",
                             target="existence") > 0.85
    assert apply_calibration(0.85, fit, kind="project",
                             target="label") < 0.5


def test_calibration_monotonic_in_predicted():
    entries = (_entries(2, 18, p=0.6) + _entries(18, 2, p=0.95))
    fit = fit_calibration(entries)
    low = apply_calibration(0.6, fit, kind="project")
    high = apply_calibration(0.95, fit, kind="project")
    assert low < high


# ----------------------------------------------------------------------
# Model labelling interface (fake labeller, deterministic fallback)
# ----------------------------------------------------------------------

def _structure(**over):
    base = dict(
        owner_user_id=uuid.uuid4(), kind="project", label="Harbour Walk",
        state="proposed", existence_confidence=0.82,
        label_confidence=0.65, derivation_key="aq:x", detector="project",
        evidence_day_count=9, source_kinds=["capture", "activitywatch"],
        pattern={"label_quality": 0.7, "anchor_phrase": "harbour walk",
                "kind_distribution": {"project": 0.65, "routine": 0.35}},
    )
    base.update(over)
    return InferredStructure(**base)


def test_labelling_request_only_for_value_gate_passers():
    assert labelling_request(_structure()) is not None
    assert labelling_request(_structure(state="candidate")) is None
    assert labelling_request(_structure(label_source="user")) is None
    sensitive = _structure(pattern={
        "label_quality": 0.7, "sensitive_category": "health"})
    assert labelling_request(sensitive) is None


@pytest.mark.asyncio
async def test_labelling_fake_refines_label_not_existence():
    structure = _structure()

    async def fake(request):
        return LabellingResult(
            kind="routine", label="Harbour Walk Group",
            label_confidence=0.9, rationale="recurring group walk")

    assert await run_labelling(structure, fake) is True
    assert structure.label == "Harbour Walk Group"
    assert structure.label_source == "llm"
    assert structure.label_confidence == 0.9
    # Kind change is the user's choice on the card, not the model's:
    # it lands as runner-up, existence untouched, never ratified.
    assert structure.kind == "project"
    assert structure.pattern["runner_up_kind"] == "routine"
    assert structure.existence_confidence == 0.82
    assert structure.state == "proposed"


@pytest.mark.asyncio
async def test_labelling_failure_falls_back_deterministically():
    structure = _structure()

    async def boom(request):
        raise RuntimeError("provider down")

    assert await run_labelling(structure, boom) is False
    assert structure.label == "Harbour Walk"
    assert await run_labelling(structure, None) is False
    invalid = LabellingResult(kind="nonsense", label="", label_confidence=7)
    assert apply_labelling_result(structure, invalid) is False
    assert structure.label == "Harbour Walk"
