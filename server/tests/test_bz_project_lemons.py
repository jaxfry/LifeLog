"""Lane BZ: project candidate recall vs junk + lemons schedule blindness.

Sim c7 parent: project F1 0.29 -> 0 (tp0 fp3 fn2), lemons 0 -> 4d,
routine tp3 -> 2. Diagnosis (BZ.md): AQ is in c7, BO/BQ merged after
c7 and cannot have caused it. AQ's texture rule counted banking/media
as non-corroborating outright and overlap suppression treated merged
time-window co-occurrence as identity, so a sustained contractor
project vanished / stayed tentative; the lemons assertion was a
stale open obligation named until the ancient cap because unknown
stakes tier (model default-off) kept legacy naming. Names here are
synthetic and distinct from sim personas.
"""

import uuid
from collections import Counter
from datetime import date, datetime, timedelta

from app.services.brief_quality import admit_obligations, named_in_brief
from app.services.inference import (
    Candidate,
    _stale_threshold_days,
    dedupe_candidates,
    label_quality,
)
from app.services.inference_signals import UnitFeatures

BASE = datetime(2027, 3, 1, 10, 0)
TODAY = date(2027, 3, 20)


def _unit(day, title, kind):
    words = [w.casefold() for w in title.split()]
    start = BASE + timedelta(days=day)
    return UnitFeatures(
        target_type="event",
        target_id=uuid.uuid4(),
        start=start,
        end=start + timedelta(hours=1),
        source_kinds={kind},
        tokens=Counter(words),
        titles=[title],
        token_source_kinds={w: {kind} for w in words},
    )


def _phrase_candidate(units, phrase="harborlight kitchen"):
    return Candidate(
        detector="project", kind="project",
        label=phrase.title(), label_confidence=0.85, units=units,
        seed_features={"detector:project"},
        pattern_extra={"anchor_phrase": phrase, "label_quality": 0.85},
    )


def test_texture_corroborates_sustained_anchor_not_originates():
    # Work titles carry the phrase for 6 days; banking payee titles
    # carry it too. Texture corroborates -> above the label gate.
    units = (
        [_unit(d, "Harborlight Kitchen quote", "activitywatch")
         for d in range(6)]
        + [_unit(d, "Harborlight Kitchen deposit", "sim.banking")
           for d in (1, 4)]
    )
    quality, reasons = label_quality(_phrase_candidate(units))
    assert quality > 0.55, reasons
    assert "single_source_anchor_tentative" not in reasons


def test_texture_only_and_clip_only_stay_suppressed():
    # Banking-only phrase: texture originating identity is junk.
    units = [_unit(d, "Harborlight Kitchen deposit", "sim.banking")
             for d in range(6)]
    quality, reasons = label_quality(_phrase_candidate(units))
    assert quality < 0.35, reasons
    # Capture-only phrase: clip-title echo stays tentative.
    units = [_unit(d, "Harborlight Kitchen quote", "capture")
             for d in range(6)]
    quality, reasons = label_quality(_phrase_candidate(units))
    assert quality == 0.5, reasons
    # Texture partner but only detector-minimum recurrence: still cap.
    units = (
        [_unit(d, "Harborlight Kitchen quote", "activitywatch")
         for d in range(3)]
        + [_unit(1, "Harborlight Kitchen deposit", "sim.banking")]
    )
    quality, reasons = label_quality(_phrase_candidate(units))
    assert quality == 0.5, reasons


def _project(phrase, units):
    return Candidate(
        detector="project", kind="project", label=phrase.title(),
        label_confidence=0.85, units=units,
        seed_features={"detector:project"},
        pattern_extra={"anchor_phrase": phrase, "label_quality": 0.85},
    )


def test_distinct_anchors_cooccurring_are_not_merge_twins():
    # Same merged windows, distinct anchors: schedule co-occurrence is
    # not identity. Neither is marked/capped; nothing merges.
    units = [_unit(d, "shared window", "activitywatch") for d in range(8)]
    big = _project("northgate dental", units)
    small = _project("harborlight kitchen", units[:6])
    kept = dedupe_candidates([big, small])
    assert len(kept) == 2
    assert all(
        not c.pattern_extra.get("merge_candidate") for c in kept)


def test_shared_anchor_word_overlap_still_pairs():
    units = [_unit(d, "shared window", "activitywatch") for d in range(8)]
    big = _project("harborlight kitchen", units)
    echo = _project("harborlight bathroom", units[:7])
    kept = dedupe_candidates([big, echo])
    marked = [c for c in kept if c.pattern_extra.get("merge_candidate")]
    assert len(kept) == 2 and len(marked) == 1  # pair, never auto-merge


def test_stale_threshold_is_cadence_relative():
    weekly = {"cadence_days": 3.5, "distinct_days": 12}
    assert _stale_threshold_days(weekly) == 14  # floor, holiday-safe
    fortnightly = {"cadence_days": 7.0, "distinct_days": 8}
    assert _stale_threshold_days(fortnightly) == 21
    monthly = {"cadence_days": 30.0, "distinct_days": 6}
    assert _stale_threshold_days(monthly) == 45
    sparse = {"cadence_days": 2.0, "distinct_days": 3}
    assert _stale_threshold_days(sparse) == 45  # too little evidence
    assert _stale_threshold_days(None) == 45


def _entry(eid, due, **kw):
    return {"id": eid, "title": eid, "status": "planned",
            "due_date": due.isoformat(), **kw}


def test_unknown_tier_stale_overdue_decays_but_counts():
    stale = _entry("stale-unknown", TODAY - timedelta(days=5))
    recent = _entry("recent-unknown", TODAY - timedelta(days=2))
    today = _entry("today-unknown", TODAY)
    explicit = _entry(
        "stale-explicit", TODAY - timedelta(days=5),
        explicit_reminder_requested=True)
    tier_a = _entry(
        "stale-a", TODAY - timedelta(days=5), stakes_tier="A")
    assert not named_in_brief(stale, TODAY)
    assert named_in_brief(recent, TODAY)
    assert named_in_brief(today, TODAY)
    assert named_in_brief(explicit, TODAY)
    assert named_in_brief(tier_a, TODAY)
    shown, overflow = admit_obligations(
        [stale, recent, today, explicit, tier_a], TODAY)
    assert {e["id"] for e in shown} == {
        "recent-unknown", "today-unknown", "stale-explicit", "stale-a"}
    assert sum(overflow.values()) == 1  # counted, never silent
