"""Megaloop INTEGRATION 12 walls: BN/BO/BP/BQ/BR/BS cross-lane seams.

- BN x BO: an uncertain extraction merged into a dated twin must not
  commit a candidate date; the merge card discloses uncertainty and
  the survivor stays dateless. Possible-word verdicts change nothing.
- BQ x BR: lemons state gate (dormant/ended/unknown/expired/
  off-schedule) runs before ask checker and DayStory context.
- BP x BO: connector subject_kind reaches the packet honestly --
  own-account system observations are self, unknown identity is
  unknown (never self by None == None), shared/joint is unknown.
- BS x BN: paraphrase recall never quotes an uncertain extraction;
  extraction without stated lineage is withheld, not egressed as self.

Synthetic data only.
"""

import uuid
from datetime import date, time

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.ask_pipeline import AskCandidate, run_ask_pipeline
from app.services.day_story import DayEvent, build_day_story, prefilter_events
from app.services.merge_adjudication import (
    apply_merge_verdicts,
    commitment_candidate_pairs,
    decide_merge_card,
)
from app.services.model_layer import (
    EvidenceItem,
    FakeModelClient,
    MergeVerdict,
    build_evidence_packet,
)
from app.services.obligation_extraction import extract_obligations
from app.services.recall_gate import assess_evidence, partition_visible
from lifelog_sdk.connector_boundary import BoundaryContext, ingest_raw
from lifelog_sdk.connectors import normalize_connector

DAY = date(2027, 3, 10)  # Wednesday


async def _user(session):
    user = User(id=uuid.uuid4(), username="i12", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    return user


@pytest.mark.asyncio
async def test_bn_bo_uncertain_merge_never_commits_date(session):
    user = await _user(session)
    dated = Commitment(
        owner_user_id=user.id, title="Course selection", status="planned",
        data={"due_date": "2027-03-18", "due_local_date": "2027-03-18"})
    uncertain = Commitment(
        owner_user_id=user.id, title="Course selection", status="planned",
        data={"extraction_uncertain": True, "date_needs_review": True,
              "date_candidates": ["2027-03-18", "2027-03-20"]})
    session.add_all([dated, uncertain])
    await session.commit()

    pairs = await commitment_candidate_pairs(session, user.id)
    assert len(pairs) == 1
    _key, pair, _records = pairs[0]
    sides = [pair.left, pair.right]
    assert any(s["extraction_uncertain"] for s in sides)
    assert any(s["date_candidates"] for s in sides)

    def verdict(confidence):
        return MergeVerdict(
            pair_id=pair.pair_id, pair_kind="commitment", verdict="same",
            confidence=confidence, status="uncertain",
            evidence_refs=[], source_refs=[], note="", pair={})

    # Possible-filter: a possible "same" changes nothing, cards nothing.
    counts = await apply_merge_verdicts(
        session, user.id, pairs, [verdict("possible")], model_snapshot={})
    assert counts["merge_cards"] == 0 and counts["abstained"] == 1

    counts = await apply_merge_verdicts(
        session, user.id, pairs, [verdict("likely")], model_snapshot={})
    assert counts["merge_cards"] == 1
    card = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "commitment_merge"))).scalars().one()
    assert card.payload["extraction_uncertain"] is True
    assert card.payload["date_candidates"] == ["2027-03-18", "2027-03-20"]
    assert "uncertain" in card.summary
    assert card.payload["auto_apply"] is False  # silence != consent

    # User accepts the merge: survivor must stay dateless/uncertain.
    assert await decide_merge_card(session, card, "accept") == "accepted"
    await session.commit()
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())
    survivor = [r for r in rows if not (r.data or {}).get("merged_into")]
    assert len(survivor) == 1
    data = survivor[0].data or {}
    assert data["extraction_uncertain"] is True
    assert data["date_needs_review"] is True
    assert data["date_candidates"] == ["2027-03-18", "2027-03-20"]
    assert not data.get("due_date") and not data.get("due_local_date")


def _ask(cid, state, **kw):
    return AskCandidate(
        id=cid, claim=f"Claim {cid} is current", evidence="seen twice",
        why_checked="checked records", p=0.9, unlocks=2, cost_of_wrong=2,
        state=state, **kw)


@pytest.mark.asyncio
async def test_bq_br_ask_lemons_gate_before_checker():
    seen = []

    async def checker(summary, candidates):
        seen.extend(c.id for c in candidates)
        return {c.id: False for c in candidates}

    candidates = [
        _ask("dormant1", "dormant"),
        _ask("ended1", "ended"),
        _ask("unknown1", "mystery"),
        _ask("expired1", "current", valid_until=date(2027, 3, 1)),
        _ask("offday1", "current", schedule_weekdays=frozenset({0, 3})),
        _ask("tentative1", "tentative"),
        _ask("current1", "current"),
    ]
    result = await run_ask_pipeline(
        candidates, evidence_summary="summary", suppression_patterns=[],
        answered_checker=checker, moment_day=DAY)
    assert sorted(seen) == ["current1", "tentative1"]
    dropped = {d["id"]: d for d in result.dropped}
    for cid in ("dormant1", "ended1", "unknown1", "expired1", "offday1"):
        assert dropped[cid]["stage"] == "lemons", dropped[cid]
    assert {a.candidate_id for a in result.selected} == {
        "current1", "tentative1"}


@pytest.mark.asyncio
async def test_bq_br_daystory_lemons_gate_before_context():
    events = [
        DayEvent(id="dormant", text="DORMANTCANARY old routine",
                 state="dormant", kind="commitment"),
        DayEvent(id="unknown", text="UNKNOWNCANARY mystery thing",
                 state="mystery", kind="commitment"),
        DayEvent(id="expired", text="EXPIREDCANARY stale pass",
                 valid_until=date(2027, 3, 1), kind="commitment"),
        DayEvent(id="offday", text="OFFDAYCANARY Tuesday swim",
                 schedule_weekdays=frozenset({1}), kind="commitment"),
        DayEvent(id="tentative", text="Maybe robotics showcase",
                 state="tentative", kind="commitment"),
        DayEvent(id="current", text="Robotics build session",
                 kind="commitment"),
    ]
    admitted = prefilter_events(events, [], day=DAY)
    assert [e.id for e in admitted] == ["tentative", "current"]

    prompts = []

    async def model(prompt):
        prompts.append(prompt)
        return ('{"story": "Robotics build session happened.", '
                '"citations": ["current", "tentative"], '
                '"dropped_commitment_ids": []}')

    result = await build_day_story(events, suppression_patterns=[],
                                   model=model, day=DAY)
    assert result.mode == "llm"
    for canary in ("DORMANTCANARY", "UNKNOWNCANARY", "EXPIREDCANARY",
                   "OFFDAYCANARY"):
        assert canary not in prompts[0]
        assert canary not in result.text
    # Model-down extractive fallback is equally leak-free.
    fallback = await build_day_story(events, suppression_patterns=[],
                                     model=None, day=DAY)
    assert "CANARY" not in fallback.text


def test_bp_bo_connector_subject_kind_reaches_packet():
    ctx = BoundaryContext(observed_at="2027-01-10T00:00:00Z",
                          self_ids={}, source_timezone="America/Vancouver")
    # Unknown identity: missing author id + missing self id != self.
    discord = ingest_raw("discord", [{
        "id": "m1", "timestamp": "2027-01-05T17:00:00Z",
        "author": {"username": "ghost"}, "content": "GHOSTCANARY hello",
    }], ctx)
    assert discord.events[0]["data"]["authorship"] == "unknown"
    assert discord.events[0]["data"]["subject_kind"] == "unknown"

    # Own-account system observation: subject self, packet-admissible.
    spotify = ingest_raw("spotify", [{
        "played_at": "2027-01-05T18:02:11Z",
        "track": {"id": "t1", "name": "Midnight City",
                  "artists": [{"name": "M83"}]},
    }], ctx)
    play = spotify.events[0]["data"]
    assert play["authorship"] == "system"
    assert play["subject_kind"] == "self"

    packet = build_evidence_packet([
        EvidenceItem("discord:m1", "GHOSTCANARY hello",
                     subject_kind=discord.events[0]["data"]["subject_kind"]),
        EvidenceItem("spotify:t1", "played Midnight City",
                     subject_kind=play["subject_kind"]),
        EvidenceItem("forgotten", "FORGOTTENCANARY no lineage stated"),
    ])
    rendered = packet.render()
    assert "Midnight City" in rendered
    assert "GHOSTCANARY" not in rendered
    assert "FORGOTTENCANARY" not in rendered
    assert packet.excluded.get("unknown_lineage") == 2

    # Shared/joint accounts fail closed; playlist owner unstated too.
    shared = normalize_connector("spotify", [{
        "kind": "play", "external_id": "x1",
        "played_at": "2027-01-05T18:02:11Z", "observed_at": "2027-01-05T19:00:00Z",
        "track_name": "Shared Song", "shared_account_possible": True}])
    assert shared[0]["data"]["subject_kind"] == "unknown"
    joint = normalize_connector("banking", [{
        "kind": "txn", "external_id": "x2",
        "occurred_at": "2027-01-05T18:02:11Z",
        "observed_at": "2027-01-05T19:00:00Z", "amount_minor": -500,
        "merchant_raw": "Shop", "joint_account": True}])
    assert joint[0]["data"]["subject_kind"] == "unknown"
    playlist = ingest_raw("spotify", [{
        "id": "pl9", "name": "mystery mix", "owner": {},
        "tracks": {"total": 3}}], ctx)
    assert playlist.events[0]["data"]["authorship"] == "unknown"
    assert playlist.events[0]["data"]["subject_kind"] == "unknown"
    # Bot messages are other-subject, never self.
    bot = normalize_connector("discord", [{
        "kind": "message", "external_id": "x3",
        "occurred_at": "2027-01-05T18:02:11Z",
        "observed_at": "2027-01-05T19:00:00Z", "authorship": "bot",
        "text": "announcement"}])
    assert bot[0]["data"]["subject_kind"] == "other"


@pytest.mark.asyncio
async def test_bs_bn_uncertain_extraction_not_recall_evidence(session):
    user = await _user(session)
    uncertain = Commitment(
        owner_user_id=user.id, title="Dental visit", status="planned",
        subject_kind="self",
        data={"extraction_uncertain": True,
              "date_candidates": ["2027-03-18", "2027-03-20"]})
    settled = Commitment(
        owner_user_id=user.id, title="Dental visit", status="planned",
        subject_kind="self", data={"due_date": "2027-03-18"})
    session.add_all([uncertain, settled])
    await session.commit()
    # Paraphrase clears the lexical gate on settled evidence...
    decision = assess_evidence(
        "When is my dentist appointment?",
        ["Dental visit due 2027-03-18"])
    assert decision.passed
    # ...but the uncertain row itself is never recall evidence.
    assert await partition_visible(
        session, user.id, "commitment", uncertain.id) is False
    assert await partition_visible(
        session, user.id, "commitment", settled.id) is True


@pytest.mark.asyncio
async def test_bn_extraction_without_lineage_withheld():
    client = FakeModelClient('{"proposals": []}')
    result = await extract_obligations(
        client, source_text="Essay due Jan 13",
        observed_at=__import__("datetime").datetime(2027, 1, 4))
    assert result["status"] == "withheld"
    assert result["proposals"] == []
    assert client.calls == []  # nothing egressed, model never called
