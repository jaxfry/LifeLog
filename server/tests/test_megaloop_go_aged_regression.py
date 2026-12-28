"""GO aged c37 regression: evidence refresh / override / cadence.

Trace (not GC/GH): aged clips arrive unstamped (clip API,
source_app=Mail, no provenance/device/connection), so GD
classifies the owner's own mailbox shared_unknown and weak-tags
every non-consequential clip. DT seeding then excludes all of
them (seeding_units empty -> no detector candidates -> St Mary
never structures, evidence_day_count stays 0 on model-minted
ratified rows, GH override guard >=4 days can never fire), and
FI evidence-clock maintenance explicitly skips weak captures
(Robotics refresh never lands, cadence never derives -> flat
threshold -> A1 dormant d75 not d45, A7 dormant d75). Decay
bucket 0 is downstream: no proposed structures, pending cards
answered/suppressed. GC sticky-keep never engages
(judge_verdict null every checkpoint).

Integration-37 pre-registered the GD adapter-contract reading
for the smoke zero-provenance arm (own renderer stamps
own-account provenance, pile strips all) but aged_driver clips
were never stamped. Aged is an own-life longitudinal scenario
with no shared pile; its mailbox adapter asserts its account
exactly as faults' adapter arm does. The unstamped shape stays
the measured-cost reading and is pinned below as a neighbour:
weak-tagged, no seed, clock frozen -- the wall does not move.

Fixtures go through real clip ingest (GD tagging included),
unlike FY/GH fixtures that insert captures directly and so
could not see this. Synthetic only, no model.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.inference import InferredStructure
from app.services.inference import run_inference

DAY0 = datetime(2027, 1, 4, 13, 0)
OWN = {"account_id": "own-mailbox", "account_label": "Own mailbox",
       "source_kind": "email"}


def _body(facet, d):
    date_s = (DAY0 + timedelta(days=d)).date().isoformat()
    bodies = {
        "live": ("St Mary Hospital", "Fatima Noor",
                 f"Your night shift at St Mary Hospital on {date_s}. "
                 "Fatima Noor is on the same rotation at St Mary "
                 "Hospital with you. - Fatima Noor"),
        "routine": ("Pottery Class", "Jonas Weber",
                    "Reminder: our weekly pottery class meets this "
                    f"week ({date_s}) at Kiln House. Jonas Weber is "
                    "bringing the clay. You attend pottery class "
                    "every week. - Jonas Weber"),
        "job": ("Elmwood Clinic", "Paula Desai",
                f"Confirming your shift at Elmwood Clinic on "
                f"{date_s}. You work the counter at Elmwood Clinic "
                "and report to Paula Desai. See you there. "
                "- Paula Desai"),
        "decoy": ("Birdwatching League", "Greta Lind",
                  f"The birdwatching league society met on {date_s}. "
                  "Greta Lind says you joined the birdwatching "
                  "league society this term and attend its "
                  "meetings. - Greta Lind"),
    }
    label, person, body = bodies[facet]
    return (f"{label} update {date_s}",
            f"From: {person} <{person.split()[0].lower()}"
            f"@example.org>\nSubject: {label} update\n\n{body}")


async def _clip(client, session, facet, d, *, stamped):
    title, text = _body(facet, d)
    body = {"title": title, "text": text, "source_app": "Mail"}
    if stamped:
        body["provenance"] = dict(OWN)
    resp = await client.post("/api/v1/captures/clip", json=body)
    assert resp.status_code == 201, resp.text
    capture = await session.get(
        Capture, uuid.UUID(resp.json()["capture"]["id"]))
    capture.captured_at = DAY0 + timedelta(days=d)
    session.add(capture)
    await session.commit()
    await session.refresh(capture)
    return capture


async def _rows(session):
    return list((await session.execute(
        select(InferredStructure))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_aged_stamped_own_mailbox_refresh_override_cadence(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Aged p2 sparse evidence, own-mailbox adapter stamped.
    for d in (0, 2, 4, 7, 10):
        for facet in ("job", "routine", "live", "decoy"):
            capture = await _clip(
                async_client, session, facet, d, stamped=True)
            assert "attribution_weak" not in (
                capture.context_hints or {}), capture.intent
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=DAY0 + timedelta(days=14),
                        labeller=False)
    await session.commit()
    rows = await _rows(session)
    live = next(r for r in rows
                if "st mary hospital" in r.label.casefold())
    # A7 structuring + GH guard inputs actually present (c37: never
    # structured, evidence_day_count 0).
    assert live.state in {"proposed", "candidate"}
    assert live.evidence_day_count >= 4, live.evidence_day_count
    assert live.existence_confidence >= 0.70
    assert live.last_evidence_at.date() == (
        DAY0 + timedelta(days=10)).date()
    # Triage-accept the routine (c37 p2), judge-drop the live
    # anchor (c36 FU shape).
    routine = next(r for r in rows
                   if "pottery" in r.label.casefold())
    routine.state = "ratified"
    routine.label_source = "user"
    routine.pattern = {**(routine.pattern or {}),
                       "was_ratified": True,
                       "ratified_at": (DAY0 + timedelta(days=11)
                                       ).isoformat()}
    live.state = "withdrawn"
    live.pattern = {**(live.pattern or {}),
                    "judge": {"verdict": "drop",
                              "evidence_days":
                                  live.evidence_day_count},
                    "withdrawn_reason": "judge_drop"}
    session.add_all([routine, live])
    await session.commit()
    # Live refresh clips d21/35; checkpoint d45.
    for d in (21, 35):
        await _clip(async_client, session, "live", d, stamped=True)
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=DAY0 + timedelta(days=45),
                        labeller=False)
    await session.commit()
    await session.refresh(live)
    await session.refresh(routine)
    # Evidence refresh lands + GH override beats the judge drop:
    # proposed for the owner, never ratified by silence.
    assert live.last_evidence_at.date() == (
        DAY0 + timedelta(days=35)).date()
    assert live.evidence_day_count >= 6
    assert live.state in {"proposed", "candidate"}, live.state
    assert live.pattern.get("judge_drop_overridden")
    # A1 cadence: weekly routine silent since d10 is dormant by
    # d45 (c37: ratified to d60, dormant d75 on flat threshold).
    assert routine.state == "dormant", routine.state
    assert (routine.pattern or {}).get("was_ratified") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_aged_unstamped_measured_cost_wall_intact(
        async_client: AsyncClient, session: AsyncSession,
        mock_user: User):
    # Neighbour / discriminator: identical clips, adapter asserts
    # nothing. GD weak-tags them; nothing seeds, a ratified row's
    # clock does not refresh from weak evidence. This is the
    # labelled measured cost, not a wall to weaken for aged.
    robotics = InferredStructure(
        owner_user_id=mock_user.id, kind="project",
        label="St Mary Hospital",
        derivation_key="model:st mary hospital",
        detector="model_layer", detector_version=1,
        state="ratified", label_source="user",
        existence_confidence=0.9, evidence_day_count=0,
        last_evidence_at=DAY0 + timedelta(days=10),
        pattern={"was_ratified": True,
                 "ratified_at": (DAY0 + timedelta(days=11)
                                 ).isoformat()})
    session.add(robotics)
    await session.commit()
    for d in (0, 2, 4, 7, 10, 21, 35):
        capture = await _clip(
            async_client, session, "live", d, stamped=False)
        assert (capture.context_hints or {}).get(
            "attribution_weak"), capture.intent
    await run_inference(session, owner_user_id=mock_user.id,
                        reference_time=DAY0 + timedelta(days=45),
                        labeller=False)
    await session.commit()
    await session.refresh(robotics)
    assert robotics.last_evidence_at == DAY0 + timedelta(days=10)
    assert robotics.evidence_day_count == 0
    assert not (robotics.pattern or {}).get("cadence_days")
    others = [r for r in await _rows(session) if r.id != robotics.id
              and "st mary" in r.label.casefold()]
    assert others == []
