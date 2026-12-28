"""GL: precision/F1 balance after c37 (GC denominator restored,
precision .167-.286, 0/8 >=.5, project F1 0 in p2).

Trace on c37A snapshots (8 cells, live structures by judge
stamp): keep 21/24 matched, uncertain 26/31, no-stamp 23/25 --
but judge-dropped-yet-GH-overridden 18/78 matched. The override
had no shape/source floor and existence does not calibrate, so
recurring texture (hash places .92/14d, merchant projects,
digit handles, descriptive routines, single-source chat/
activity projects) carded and ratified over correct judge
drops. Classification of the 78: texture shape 1/51 matched,
deterministic-override-eligible (multi-source/consequential/
authored) 16/17, strong single-source project/routine review
pool 1/10. GL floors override authority, routes the review
pool to second opinion, demotes keep/uncertain of texture
shapes, and makes texture drops sticky in inference.
Synthetic only, fake verdicts, no network.
"""

import uuid
from datetime import datetime, timedelta

import pytest

from app.models.auth import User
from app.models.inference import InferredStructure
from app.services.inference import (
    judge_drop_overridden_by_evidence,
    judge_drop_override_eligible,
    texture_shape,
)
from app.services.model_layer import (
    EvidenceItem,
    apply_standing_judge_verdicts,
    build_evidence_packet,
    candidates_from_deterministic,
    drop_needs_second_opinion,
    standing_judge_items,
)

NOW = datetime(2027, 1, 18, 3, 0)


def test_texture_shape_and_override_floor():
    # Texture: never override-eligible, however strong.
    assert texture_shape("place", "Place 39EB")
    assert texture_shape("routine", "Place 39EB · Mon/Thu 4:00")
    assert texture_shape("household", "Place F1EF",
                         ["single_source", "inbound_only"])
    assert texture_shape("routine", "Mon/Tue 7:00 · Place F1EF",
                         ["descriptive_only"])
    assert texture_shape("project", "Tim Hortons",
                         ["single_source", "label_below_floor"])
    assert texture_shape("person", "Lurker42", ["weak_label"])
    assert not judge_drop_overridden_by_evidence(
        0.92, 14, 0, kind="place", label="Place 39EB",
        source_kinds=["lifelog_ios"])
    # Facet-shaped: multi-source, consequential, authored single.
    assert judge_drop_override_eligible(
        "project", "St Mary Hospital", [],
        ["sim.banking", "sim.teams"])
    assert judge_drop_override_eligible(
        "project", "St Mary Hospital", [], ["calendar"])
    assert judge_drop_override_eligible(
        "employment", "Sunshine Daycare", ["single_source"],
        ["lifelog_ios"])
    assert judge_drop_override_eligible(
        "person", "Samp", ["single_source", "weak_label"],
        ["sim.discord"])
    assert judge_drop_override_eligible(
        "routine", "Acme Client · Mon/Tue 19:44 · Place 6811", [],
        ["activitywatch", "sim.teams"])
    # Single-source chat/activity project/routine: review pool,
    # not deterministic override (Anime vs Robot Arm).
    assert not judge_drop_override_eligible(
        "project", "Anime Lounge",
        ["single_source", "weak_label"], ["sim.discord"])
    assert not judge_drop_override_eligible(
        "project", "Robot Arm Main",
        ["single_source", "weak_label"], ["activitywatch"])
    assert not judge_drop_override_eligible(
        "routine", "Nurses Lounge · Mon/Tue 11:00",
        ["single_source"], ["sim.discord"])
    # Legacy thresholds-only call unchanged (GH pin).
    assert judge_drop_overridden_by_evidence(0.74, 5, 2)


def test_review_routing_floors():
    strong_single = {"kind": "project", "label": "Robot Arm Main",
                     "evidence_days": 11,
                     "evidence_holds": ["single_source",
                                        "weak_label"],
                     "source_kinds": ["activitywatch"]}
    assert not drop_needs_second_opinion(strong_single)
    assert drop_needs_second_opinion(
        strong_single, strong_evidence=True)
    # Texture never earns review, strong or not.
    assert not drop_needs_second_opinion(
        {"kind": "project", "label": "Tim Hortons",
         "evidence_days": 7,
         "evidence_holds": ["label_below_floor"],
         "source_kinds": ["sim.banking", "capture"]},
        strong_evidence=True)
    assert not drop_needs_second_opinion(
        {"kind": "place", "label": "Place 39EB",
         "evidence_days": 14, "evidence_holds": []},
        strong_evidence=True)


async def _user(session):
    user = User(id=uuid.uuid4(), username="gl", is_superuser=False,
                is_active=True, hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


def _row(owner_id, kind, label, *, days=10, existence=0.85,
         sources=("sim.discord",), holds=("single_source",),
         pattern=None, state="proposed"):
    row = InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label,
        derivation_key=f"gl:{kind}:{label.casefold()}",
        detector=kind, state=state, label_source="llm",
        existence_confidence=existence, label_confidence=0.8,
        evidence_day_count=days, source_kinds=list(sources),
        last_evidence_at=NOW - timedelta(days=1),
        pattern=pattern or {"evidence_holds": list(holds)})
    row.id = uuid.uuid4()
    return row


def _standing(rows):
    items = [EvidenceItem("src-1", "evidence", source_kind="calendar",
                          subject_kind="self")]
    candidates = candidates_from_deterministic([{
        "id": str(r.id), "kind": r.kind, "label": r.label,
        "evidence_refs": ["src-1"], "count": r.evidence_day_count,
        "source_kinds": list(r.source_kinds or []),
        "state": r.state, "label_source": r.label_source,
        "detector": r.detector,
        "evidence_holds": (r.pattern or {}).get(
            "evidence_holds") or [],
        "descriptive_only": bool(
            (r.pattern or {}).get("descriptive_only")),
        "judge_verdict": ((r.pattern or {}).get("judge") or {}).get(
            "verdict"),
        "judge_evidence_days": ((r.pattern or {}).get(
            "judge") or {}).get("evidence_days"),
        "judge_drop_overridden": bool(
            (r.pattern or {}).get("judge_drop_overridden")),
    } for r in rows])
    return standing_judge_items(
        build_evidence_packet(items, candidates=candidates))


@pytest.mark.asyncio
async def test_texture_keep_uncertain_demoted_and_hash_no_override(
        session):
    user = await _user(session)
    hash_place = _row(user.id, "place", "Place 39EB", days=14,
                      existence=0.92, sources=("lifelog_ios",))
    merchant = _row(user.id, "project", "Tim Hortons", days=7,
                    sources=("sim.banking",),
                    holds=("single_source", "label_below_floor"))
    handle = _row(user.id, "person", "Lurker42", days=15,
                  holds=("single_source", "weak_label"))
    session.add_all([hash_place, merchant, handle])
    await session.commit()
    counts = await apply_standing_judge_verdicts(
        session, user.id,
        _standing([hash_place, merchant, handle]),
        {"verdicts": [
            {"kind": "place", "label": "Place 39EB",
             "verdict": "keep", "reason": "recurring"},
            {"kind": "project", "label": "Tim Hortons",
             "verdict": "uncertain", "reason": "thin"},
            {"kind": "person", "label": "Lurker42",
             "verdict": "drop", "reason": "handle"},
        ]}, kept_labels=set(), now=NOW)
    await session.commit()
    assert counts["texture_demoted"] == 2
    assert counts["drop"] == 3
    assert counts["drop_overridden_evidence"] == 0
    for row in (hash_place, merchant, handle):
        await session.refresh(row)
        assert row.state == "withdrawn"
        assert not (row.pattern or {}).get("judge_drop_overridden")


@pytest.mark.asyncio
async def test_strong_single_project_drop_reviews_not_cards(session):
    user = await _user(session)
    anime = _row(user.id, "project", "Anime Lounge",
                 holds=("single_source", "weak_label"))
    robot = _row(user.id, "project", "Robot Arm Main",
                 sources=("activitywatch",),
                 holds=("single_source", "weak_label"))
    mary = _row(user.id, "project", "St Mary Hospital",
                sources=("calendar",), holds=())
    session.add_all([anime, robot, mary])
    await session.commit()
    counts = await apply_standing_judge_verdicts(
        session, user.id, _standing([anime, robot, mary]),
        {"verdicts": [
            {"kind": "project", "label": "Anime Lounge",
             "verdict": "drop", "reason": "chat server"},
            {"kind": "project", "label": "Robot Arm Main",
             "verdict": "drop", "reason": "thin"},
            {"kind": "project", "label": "St Mary Hospital",
             "verdict": "drop", "reason": "org echo"},
        ]}, kept_labels=set(), now=NOW)
    await session.commit()
    # Authored-source St Mary overrides deterministically (GH);
    # chat/activity singles defer to second opinion, carding
    # nothing yet.
    assert counts["drop_overridden_evidence"] == 1
    assert counts["drop_deferred"] == 2
    assert counts["drop"] == 0
    await session.refresh(mary)
    assert mary.state == "proposed"
    for row in (anime, robot):
        await session.refresh(row)
        assert row.state == "candidate"
        assert row.pattern["judge"]["verdict"] == "drop_review"
    # Final pass: confirmed drop withdraws (no override rescue),
    # overturn to uncertain asks.
    review = counts["drop_review_items"]
    esc = await apply_standing_judge_verdicts(
        session, user.id, review, {"verdicts": [
            {"kind": "project", "label": "Anime Lounge",
             "verdict": "drop", "reason": "confirmed texture"},
            {"kind": "project", "label": "Robot Arm Main",
             "verdict": "uncertain", "reason": "named, recurring"},
        ]}, kept_labels=set(), now=NOW, final=True)
    await session.commit()
    assert esc["drop"] == 1 and esc["uncertain"] == 1
    assert esc["drop_overridden_evidence"] == 0
    await session.refresh(anime)
    await session.refresh(robot)
    assert anime.state == "withdrawn"
    assert robot.state == "candidate"
    assert robot.pattern["judge"]["verdict"] == "uncertain"


@pytest.mark.asyncio
async def test_pre_gl_texture_override_unsticks(session):
    user = await _user(session)
    junk = _row(user.id, "place", "Place 066A", days=6,
                sources=("lifelog_ios",), pattern={
                    "evidence_holds": ["single_source"],
                    "judge": {"verdict": "drop", "evidence_days": 3},
                    "judge_drop_overridden": {"reason": "pre-gl"}})
    mary = _row(user.id, "project", "St Mary Hospital",
                sources=("calendar",), holds=(), pattern={
                    "evidence_holds": [],
                    "judge": {"verdict": "drop", "evidence_days": 5},
                    "judge_drop_overridden": {"reason": "gh"}})
    labels = [i["label"] for i in _standing([junk, mary])]
    assert labels == ["Place 066A"]
