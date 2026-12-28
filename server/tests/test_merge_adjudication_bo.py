"""BO: nightly adjudication wiring + wrong-merge gate, harder variants.

BJ traps reproduced as code gates, plus the implicit variants BJ
named as owed: same full name two people, nickname colliding with
another person's name, rename+move simultaneously, series-vs-instance
cancel, cancel-then-reinstate, same-phrase AM/PM routines, chain
branches, subset cousin. Similarity generates candidate pairs; only
exact identity pre-merges; the (fake) model adjudicates; merges are
user cards; conflict is a state the system can sit in.
"""

import json
import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure, UserConstraint
from app.models.ingest import Event, RawLog
from app.services.commitments import find_obligation_match
from app.services.inbox import (
    decide_review_item,
    reinstatement_candidate,
    review_source_obligation_claim,
)
from app.services.inference import (
    Candidate,
    _person_identities,
    dedupe_candidates,
)
from app.services.inference_calibration import fit_confidence_words
from app.services.inference_signals import UnitFeatures
from app.services.merge_adjudication import all_candidate_pairs
from app.services.model_layer import (
    EvidenceItem,
    FakeModelClient,
    MergePair,
    build_evidence_packet,
    build_prompt,
    validate_merge_verdicts,
    validate_proposals,
)
from app.services.nightly_adjudication import run_model_nightly_for_owner

NOW = datetime(2027, 3, 10, 3, 45)
BASE = datetime(2027, 2, 1, 10, 0)


# ---------------------------------------------------------------- unit

def test_token_subset_people_never_merge():
    identities = _person_identities({
        "Elena Brooks", "Elena Brooks-Smith",  # BJ subset cousin
        "Leo Nova", "Leo Park (Nova)",          # AQ's own example
        "Sam Ortiz", "Sam Ortiz",               # exact: one identity
    })
    assert identities["Elena Brooks"] != identities["Elena Brooks-Smith"]
    assert identities["Leo Nova"] != identities["Leo Park (Nova)"]
    # DO (c24 wrong merges): initial-unique is similarity, not exact
    # identity -- it proposes a merge pair, never pre-merges.
    merged = _person_identities({"F. Hassan", "Fatima Hassan"})
    assert merged["F. Hassan"] != merged["Fatima Hassan"]
    # Ambiguous initial stays separate (namesakes).
    ambiguous = _person_identities(
        {"C. Delaney", "Chris Delaney", "Clara Delaney"})
    assert ambiguous["C. Delaney"] not in {
        ambiguous["Chris Delaney"], ambiguous["Clara Delaney"]}


def _unit(day, title, hour=10):
    start = BASE + timedelta(days=day, hours=hour - 10)
    words = [w.casefold() for w in title.split()]
    return UnitFeatures(
        target_type="event", target_id=uuid.uuid4(), start=start,
        end=start + timedelta(hours=1), source_kinds={"calendar"},
        tokens=Counter(words), titles=[title])


def _candidate(detector, kind, label, units, **extra):
    return Candidate(
        detector=detector, kind=kind, label=label, label_confidence=0.8,
        units=units, seed_features={f"detector:{detector}"},
        pattern_extra=extra)


def test_same_phrase_routines_and_containment_projects_become_pairs():
    morning = _candidate(
        "routine", "routine", "Choir Practice",
        [_unit(d, "Choir Practice", hour=9) for d in (0, 7, 14)],
        routine_signature="hall|weekend|9", semantic_phrase="choir practice")
    evening = _candidate(
        "routine", "routine", "Choir Practice",
        [_unit(d, "Choir Practice", hour=19) for d in (2, 9, 16)],
        routine_signature="hall|weekday|18",
        semantic_phrase="choir practice")
    garden = _candidate(
        "project", "project", "Community Garden",
        [_unit(d, "Community Garden") for d in (0, 3, 6)],
        anchor_phrase="community garden")
    assoc = _candidate(
        "project", "project", "Community Garden Association",
        [_unit(d, "Community Garden Association") for d in (1, 4)],
        anchor_phrase="community garden association")
    kept = dedupe_candidates([morning, evening, garden, assoc])
    # Nothing similarity-merged away: all four survive...
    assert len(kept) == 4
    # ...and the weaker twin of each pair is marked for adjudication.
    marked = [c for c in kept if c.pattern_extra.get("merge_candidate")]
    assert len(marked) == 2
    reasons = {c.pattern_extra["merge_candidate"]["reason"] for c in marked}
    assert reasons == {"same_routine_phrase", "project_containment"}


def test_possible_word_filtered_but_merge_question_still_cards():
    packet = build_evidence_packet([
        EvidenceItem("s1", "Harbour Robotics meets Tuesdays", subject_kind="self"),
        EvidenceItem("s2", "Priya Nair reviewed the build", subject_kind="self")])
    result = validate_proposals({"structures": [
        {"kind": "project", "label": "Harbour Robotics",
         "confidence": "possible", "evidence": ["e0001"]},
        {"kind": "project", "label": "Harbour Robotics",
         "confidence": "likely", "evidence": ["e0001"]},
        {"kind": "people", "label": "Priya Nair", "confidence": "guessing",
         "evidence": ["e0002"], "merge_of": ["Priya N", "Priya Nair"]},
    ]}, packet)
    assert [p.label for p in result.accepted] == [
        "Harbour Robotics", "Priya Nair"]
    assert result.accepted[1].user_only
    assert result.demoted[0]["reason"] == "low_confidence_word"


def test_prompt_seeds_l2_with_distrust_and_pairs():
    from app.services.model_layer import candidates_from_deterministic

    packet = build_evidence_packet(
        [EvidenceItem("s1", "Budget review with finance team", subject_kind="self")],
        candidates=candidates_from_deterministic(
            [{"id": "c1", "kind": "project", "label": "Budget review",
              "evidence_refs": ["s1"]}]),
        merge_pairs=[MergePair(
            pair_id="pair-x", pair_kind="commitment",
            left={"title": "Budget review", "context": "finance"},
            right={"title": "Budget review", "context": "product"},
            reason="same_title_two_records", similarity=1.0)])
    prompt = build_prompt(packet)
    assert "unverified, many are wrong" in prompt
    assert "l2_seed_unverified" in prompt
    assert "merge_candidate_pairs" in prompt
    assert "last event wins" in prompt
    assert "completeness over" in prompt  # EF v3 arm-B shape
    assert "at most 5 questions" in prompt
    assert "certain = evidence is unambiguous" in prompt


def test_merge_verdict_validation_gates():
    packet = build_evidence_packet(
        [EvidenceItem("s1", "Choir practice Sunday morning", subject_kind="self")],
        merge_pairs=[MergePair(
            pair_id="pair-1", pair_kind="routine",
            left={"label": "Choir Practice"}, right={"label": "Choir Practice"},
            reason="same_routine_phrase", evidence_refs=("s1",))])
    result = validate_merge_verdicts({"merge_verdicts": [
        {"pair_id": "pair-1", "verdict": "same", "confidence": "possible",
         "evidence": ["e0001"]},
        {"pair_id": "pair-nope", "verdict": "same", "confidence": "certain",
         "evidence": ["e0001"]},
    ]}, packet)
    assert len(result.verdicts) == 1
    assert not result.verdicts[0].actionable  # possible never merges
    assert result.rejected[0]["reason"] == "unknown_or_duplicate_pair"
    hallucinated = validate_merge_verdicts({"merge_verdicts": [
        {"pair_id": "pair-1", "verdict": "different",
         "confidence": "certain", "evidence": ["e9999"]}]}, packet)
    assert hallucinated.rejected[0]["reason"] == "hallucinated_refs"
    conflict = validate_merge_verdicts({"merge_verdicts": [
        {"pair_id": "pair-1", "verdict": "conflict",
         "confidence": "likely", "evidence": ["e0001"]}]}, packet)
    assert conflict.verdicts[0].status == "conflict"
    assert conflict.verdicts[0].actionable


def test_confidence_word_calibration_per_model_prompt():
    entries = (
        [{"verdict": "ratified",
          "snapshot": {"confidence_word": "certain", "model": "fake-1",
                       "prompt_version": "bo-nightly-v2"}}] * 11
        + [{"verdict": "rejected",
            "snapshot": {"confidence_word": "certain", "model": "fake-1",
                         "prompt_version": "bo-nightly-v2"}}]
        + [{"verdict": "rejected",
            "snapshot": {"confidence_word": "possible", "model": "fake-1",
                         "prompt_version": "bo-nightly-v2"}}] * 3)
    fit = fit_confidence_words(entries)
    certain = fit[("fake-1", "bo-nightly-v2", "certain")]
    assert certain["n"] == 12 and certain["rate"] > 0.8
    # Below the fit floor: no fake precision.
    assert fit[("fake-1", "bo-nightly-v2", "possible")]["rate"] is None


def test_reinstatement_candidate_shapes():
    assert reinstatement_candidate(
        "The cancelled Budget review is back on") == "Budget review"
    assert reinstatement_candidate(
        "Reinstated: Harbour workshop") == "Harbour workshop"
    assert reinstatement_candidate(
        "Budget review is no longer cancelled") == "Budget review"
    assert reinstatement_candidate("Budget review due Friday") is None


# ------------------------------------------------------------------- DB

async def _user(session):
    user = User(id=uuid.uuid4(), username="bo", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    return user


async def _event(session, user, title, *, subject_kind="self",
                 subject_id=None, when=None, source="calendar"):
    raw = RawLog(owner_user_id=user.id, device_id="synthetic",
                 extension_id="synthetic", payload={},
                 payload_hash=uuid.uuid4().hex)
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=user.id, source_log_id=raw.id,
        event_type="calendar_event", start_time=when or NOW - timedelta(days=1),
        end_time=(when or NOW - timedelta(days=1)) + timedelta(hours=1),
        data={"source": source, "title": title},
        subject_kind=subject_kind, subject_id=subject_id)
    session.add(event)
    await session.flush()
    return event


def _structure(user, detector, kind, label, **pattern):
    return InferredStructure(
        owner_user_id=user.id, kind=kind, label=label, state="proposed",
        existence_confidence=0.8, label_confidence=0.8,
        derivation_key=f"test:{detector}:{uuid.uuid4().hex[:12]}",
        detector=detector, pattern=pattern, evidence_day_count=5)


@pytest.mark.asyncio
async def test_similarity_title_is_uncertain_exact_is_confident(session):
    user = await _user(session)
    session.add(Commitment(
        owner_user_id=user.id, title="Chemistry titration lab report",
        status="planned", data={"due_date": "2027-03-12"}))
    await session.commit()
    similar = await find_obligation_match(
        session, owner=user.id,
        title="Submit Chemistry titration lab report")
    assert similar["match"] == "uncertain"  # candidate pair, not a merge
    exact = await find_obligation_match(
        session, owner=user.id, title="Chemistry titration lab report")
    assert exact["match"] == "confident"


@pytest.mark.asyncio
async def test_nightly_end_to_end_fake_model(session):
    user = await _user(session)
    await _event(session, user, "Harbour Robotics meets Tuesdays")
    await _event(session, user, "UNKNOWNLINEAGE canary note",
                 subject_kind="unknown")
    await _event(session, user, "Choir Practice Sunday 09:00 hall")
    await _event(session, user, "Choir Practice Wednesday 19:00 hall")
    morning = _structure(
        user, "routine", "routine", "Choir Practice",
        semantic_phrase="choir practice", routine_signature="hall|weekend|9",
        median_start_hour=9)
    evening = _structure(
        user, "routine", "routine", "Choir Practice",
        semantic_phrase="choir practice", routine_signature="hall|weekday|18",
        median_start_hour=19)
    elena = _structure(user, "person", "person", "Elena Brooks",
                       person="name:elena brooks",
                       person_forms=["Elena Brooks"])
    cousin = _structure(user, "person", "person", "Elena Brooks-Smith",
                        person="name:elena brooks smith",
                        person_forms=["Elena Brooks-Smith"])
    session.add_all([morning, evening, elena, cousin])
    finance = Commitment(
        owner_user_id=user.id, title="Budget review", status="planned",
        data={"due_date": "2027-03-12", "action_context": "finance team"})
    product = Commitment(
        owner_user_id=user.id, title="Budget review", status="planned",
        data={"due_date": "2027-03-19", "action_context": "product team"})
    session.add_all([finance, product])
    await session.commit()

    pairs = await all_candidate_pairs(session, user.id)
    by_reason = {pair.reason: pair for _k, pair, _r in pairs}
    assert "same_routine_phrase" in by_reason
    assert "person_name_subset" in by_reason
    assert "same_title_two_records" in by_reason

    # Integration-12: evidence refs are assigned in deterministic
    # (date, source_ref) order, not insertion order; a real model reads
    # refs from the prompt, so the fake must too.
    from app.services.nightly_adjudication import collect_evidence_items
    _items = await collect_evidence_items(session, user.id, now=NOW)
    _packet = build_evidence_packet(_items)
    _ref = {i["text"]: i["ref"] for i in _packet.items}
    harbour = _ref["Harbour Robotics meets Tuesdays"]
    choir_sun = _ref["Choir Practice Sunday 09:00 hall"]
    choir_wed = _ref["Choir Practice Wednesday 19:00 hall"]
    raw = json.dumps({
        "structures": [
            {"kind": "project", "label": "Harbour Robotics",
             "status": "current", "confidence": "likely",
             "evidence": [harbour]},
            {"kind": "other", "label": "Choir", "confidence": "possible",
             "evidence": [choir_sun]},
        ],
        "merge_verdicts": [
            {"pair_id": by_reason["same_routine_phrase"].pair_id,
             "verdict": "different", "confidence": "certain",
             "evidence": [choir_sun, choir_wed],
             "note": "Sunday morning vs Wednesday evening groups"},
            {"pair_id": by_reason["same_title_two_records"].pair_id,
             "verdict": "conflict", "confidence": "likely",
             "status": "conflict", "evidence": [harbour],
             "note": "two due dates, no resolution"},
            {"pair_id": by_reason["person_name_subset"].pair_id,
             "verdict": "same", "confidence": "possible",
             "evidence": [harbour], "note": "maybe cousins"},
        ],
        "abstentions": []})
    client = FakeModelClient(raw)
    result = await run_model_nightly_for_owner(
        session, user.id, client=client, now=NOW)
    await session.commit()

    assert result["status"] == "complete"
    assert result["cards"] == 1            # possible filtered
    assert result["different"] == 1
    assert result["conflict_cards"] == 1
    assert result["merge_cards"] == 0      # possible "same" never merges
    assert result["abstained"] == 1
    assert result["excluded"].get("unknown_lineage") == 1
    packet = client.calls[0]
    assert "UNKNOWNLINEAGE" not in packet.render()
    assert "l2_seed_unverified" in packet.render()

    cards = list((await session.execute(select(ReviewItem))).scalars())
    kinds = sorted(c.kind for c in cards)
    assert kinds == ["identity_conflict", "inferred_structure"]
    conflict_card = next(c for c in cards if c.kind == "identity_conflict")
    assert conflict_card.payload["adjudication"]["verdict"] == "conflict"
    # Conflict is first-class state on both records, nothing overwritten.
    await session.refresh(finance)
    await session.refresh(product)
    assert finance.data["identity_conflict"]["status"] == "open"
    assert finance.data["due_date"] == "2027-03-12"
    assert product.data["due_date"] == "2027-03-19"
    # Different verdict is a durable split: pair never re-flagged.
    constraints = list((await session.execute(
        select(UserConstraint))).scalars())
    assert any((c.payload or {}).get("verdict") == "different"
               for c in constraints)
    pairs_after = await all_candidate_pairs(session, user.id)
    assert "same_routine_phrase" not in {
        p.reason for _k, p, _r in pairs_after}
    # Calibration snapshot carries model + prompt.
    ledger = list((await session.execute(select(AskLedgerEntry))).scalars())
    assert ledger and all(
        (e.snapshot or {}).get("model") == "fake-1"
        and (e.snapshot or {}).get("prompt_version") == "pr1-nightly-v8"
        for e in ledger)

    # User resolves the conflict as keep-both: state resolves, split sticks.
    await decide_review_item(session, conflict_card, "keep_both")
    await session.commit()
    await session.refresh(finance)
    assert finance.data["identity_conflict"]["status"] == "resolved"
    assert finance.status == "planned" and product.status == "planned"


@pytest.mark.asyncio
async def test_model_card_accept_ratifies_and_reject_sticks(session):
    user = await _user(session)
    await _event(session, user, "Harbour Robotics meets Tuesdays")
    raw = json.dumps({"structures": [
        {"kind": "project", "label": "Harbour Robotics",
         "status": "current", "confidence": "likely",
         "evidence": ["e0001"]}], "abstentions": []})
    await run_model_nightly_for_owner(
        session, user.id, client=FakeModelClient(raw), now=NOW)
    await session.commit()
    card = (await session.execute(select(ReviewItem))).scalars().one()
    await decide_review_item(session, card, "accept")
    await session.commit()
    structure = (await session.execute(
        select(InferredStructure))).scalars().one()
    assert structure.state == "ratified"
    assert structure.label == "Harbour Robotics"
    ledger = list((await session.execute(select(AskLedgerEntry))).scalars())
    assert ledger[0].verdict == "ratified"


async def _claim(session, user, statement, *, observed=NOW):
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=observed, text_content=statement)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9,
        data={"statement": statement, "quote": statement,
              "grounding_exact": True,
              "observed_at": observed.isoformat(), "timezone": "UTC",
              "capture_id": str(capture.id),
              "observation_kind": "statement", "proposed_action": None})
    session.add(claim)
    await session.flush()
    return claim


@pytest.mark.asyncio
async def test_cancel_then_reinstate_last_event_wins(session):
    user = await _user(session)
    record = Commitment(
        owner_user_id=user.id, title="Harbour workshop", status="planned",
        data={"due_date": "2027-03-20"})
    session.add(record)
    await session.commit()

    # Cancellation announcement cards (user decision pending)...
    claim = await _claim(session, user, "Cancelled: Harbour workshop")
    card = await review_source_obligation_claim(
        session, owner=user.id, claim=claim)
    await session.commit()
    assert card is not None
    assert (card.payload or {}).get("cancellation")

    # ...then a newer reinstatement supersedes the pending card.
    claim2 = await _claim(
        session, user, "The cancelled Harbour workshop is back on",
        observed=NOW + timedelta(days=1))
    handled = await review_source_obligation_claim(
        session, owner=user.id, claim=claim2)
    await session.commit()
    assert handled is None
    await session.refresh(card)
    await session.refresh(record)
    assert card.status == "dismissed"
    assert record.status == "planned"
    assert record.data["status_history"][-1]["status"] == "reinstated"

    # A stale cancellation (observed before the reinstatement) is ignored.
    claim3 = await _claim(
        session, user, "Cancelled: Harbour workshop",
        observed=NOW - timedelta(days=1))
    stale = await review_source_obligation_claim(
        session, owner=user.id, claim=claim3)
    await session.commit()
    assert stale is None
    await session.refresh(record)
    assert record.status == "planned"


@pytest.mark.asyncio
async def test_reinstatement_reopens_cancelled_via_card(session):
    user = await _user(session)
    record = Commitment(
        owner_user_id=user.id, title="Harbour workshop", status="cancelled",
        data={"due_date": "2027-03-20", "status_history": [
            {"status": "cancelled",
             "observed_at": (NOW - timedelta(days=2)).isoformat(),
             "source": "test"}]})
    session.add(record)
    await session.commit()
    claim = await _claim(session, user, "Reinstated: Harbour workshop")
    card = await review_source_obligation_claim(
        session, owner=user.id, claim=claim)
    await session.commit()
    assert card is not None
    assert (card.payload or {}).get("reinstatement")
    await decide_review_item(session, card, "accept")
    await session.commit()
    await session.refresh(record)
    assert record.status == "planned"
    assert record.data["status_history"][-1]["status"] == "reinstated"
