"""CZ1: c8 crash (brief reader_abstention payload) + duplicate obligations.

c8 shapes: (1) compile_context_brief crashed AttributeError payload on a
BaseRow when a pending reader_abstention was in scope; (2) silent
duplicate obligations exploded after BO removed similarity-confident
matching -- paraphrased restatements minted fresh commitments, and BX
held copies coexisted with plain copies of the same obligation.
Dedupe identity is source/capture + title-core + due + subject, never
title alone (BJ same-title-distinct trap) and never similarity alone.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.commitments import find_obligation_match
from app.services.mcp_server import compile_context_brief

ZONE = "America/Vancouver"


def _due(days: int = 10) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


async def _grant(session: AsyncSession, user: User) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_cz1",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


def _commitment(user: User, title: str, *, due: str | None = None,
                status: str = "planned", data: dict | None = None,
                subject_id: uuid.UUID | None = None) -> Commitment:
    payload: dict = {"deadline_timezone": ZONE}
    if due:
        payload["due_date"] = due
        payload["due_local_date"] = due
    payload.update(data or {})
    return Commitment(owner_user_id=user.id, title=title, status=status,
                      data=payload, subject_id=subject_id)


async def _capture(session: AsyncSession, user: User, text: str,
                   **kw) -> Capture:
    capture = Capture(
        user_id=user.id, kind=kw.pop("kind", "note"), status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None), timezone=ZONE,
        text_content=text, **kw)
    session.add(capture)
    await session.flush()
    return capture


# --------------------------------------------------------------- crash

@pytest.mark.asyncio
async def test_brief_pending_reader_abstention_does_not_crash(
    session: AsyncSession, mock_user: User,
) -> None:
    """c8 multiseed s7 p1: pending reader_abstention in brief scope."""
    rescue = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Couldn't read this note", status="pending",
        payload={"rescue_obligations": [
            {"title": "Submit titration lab report", "due_date": _due()}]})
    hint = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Couldn't read this photo", status="pending", payload={})
    session.add_all([rescue, hint])
    await session.commit()

    brief = await compile_context_brief(
        session, await _grant(session, mock_user), max_chars=6000)
    # Rescue hint is a real dated obligation decision: pending count.
    # Plain abstention is counted separately, never crashes the brief.
    assert brief["pending_inbox_count"] == 1
    assert brief["abstention_count"] == 1


# ------------------------------------------------- identity-key matching

@pytest.mark.asyncio
async def test_paraphrase_same_due_same_subject_is_confident_identity(
    session: AsyncSession, mock_user: User,
) -> None:
    due = _due()
    existing = _commitment(mock_user, "Chemistry titration lab report",
                           due=due)
    session.add(existing)
    await session.commit()
    match = await find_obligation_match(
        session, owner=mock_user.id,
        title="Submit Chemistry titration lab report", due_date=due)
    assert match is not None and match["match"] == "confident"
    assert match["record"].id == existing.id


@pytest.mark.asyncio
async def test_paraphrase_different_due_is_not_confident(
    session: AsyncSession, mock_user: User,
) -> None:
    """Similarity + different due may be distinct work (BJ): uncertain."""
    session.add(_commitment(mock_user, "Chemistry titration lab report",
                            due=_due(10)))
    await session.commit()
    match = await find_obligation_match(
        session, owner=mock_user.id,
        title="Submit Chemistry titration lab report", due_date=_due(17))
    assert match is not None and match["match"] == "uncertain"


@pytest.mark.asyncio
async def test_same_title_distinct_dues_resolve_by_due_identity(
    session: AsyncSession, mock_user: User,
) -> None:
    """BJ trap: two same-title obligations, different dues. A restatement
    carrying one due resolves to that record, not ambiguous_exact."""
    first = _commitment(mock_user, "Submit timesheet", due=_due(3))
    second = _commitment(mock_user, "Submit timesheet", due=_due(10))
    session.add_all([first, second])
    await session.commit()
    match = await find_obligation_match(
        session, owner=mock_user.id, title="Submit timesheet",
        due_date=_due(10))
    assert match is not None and match["match"] == "confident"
    assert match["record"].id == second.id
    # No due to disambiguate: still ambiguous, never a silent pick.
    match = await find_obligation_match(
        session, owner=mock_user.id, title="Submit timesheet")
    assert match is not None and match["match"] == "ambiguous_exact"


@pytest.mark.asyncio
async def test_identity_does_not_cross_subject_partition(
    session: AsyncSession, mock_user: User,
) -> None:
    due = _due()
    session.add(_commitment(mock_user, "Chemistry titration lab report",
                            due=due, subject_id=uuid.uuid4()))
    capture = await _capture(session, mock_user, "my note")
    await session.commit()
    match = await find_obligation_match(
        session, owner=mock_user.id,
        title="Submit Chemistry titration lab report", due_date=due,
        source_capture_id=capture.id)
    assert match is None


@pytest.mark.asyncio
async def test_numbered_distinct_work_never_identity_matches(
    session: AsyncSession, mock_user: User,
) -> None:
    due = _due()
    session.add(_commitment(mock_user, "Problem set 7", due=due))
    await session.commit()
    match = await find_obligation_match(
        session, owner=mock_user.id, title="Submit problem set 8",
        due_date=due)
    assert match is None or match["match"] != "confident"


# ------------------------------------------- confirm path mints no twin

async def _claim(session: AsyncSession, user: User, capture: Capture,
                 title: str, due: str) -> MemoryClaim:
    day = datetime.fromisoformat(due).date()
    phrase = f"due {day.strftime('%B')} {day.day}, {day.year}"
    quote = f"{title} is {phrase}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
              "timezone": ZONE, "capture_id": str(capture.id),
              "proposed_action": {"title": title, "intent": "obligation",
                                  "operation": "track",
                                  "due_expression": phrase,
                                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    return claim


@pytest.mark.asyncio
async def test_confirm_paraphrase_restatement_merges_not_duplicates(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.commitments import confirm_source_obligation

    due = _due()
    existing = _commitment(mock_user, "Chemistry titration lab report",
                           due=due, data={"capture_ids": [str(uuid.uuid4())]})
    session.add(existing)
    capture = await _capture(session, mock_user, "teacher email")
    claim = await _claim(session, mock_user, capture,
                         "Submit Chemistry titration lab report", due)
    await session.commit()
    record = await confirm_source_obligation(
        session, owner=mock_user.id, claim_id=claim.id)
    await session.commit()
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
    assert record.id == existing.id


@pytest.mark.asyncio
async def test_confirm_against_held_copy_mints_no_plain_twin(
    session: AsyncSession, mock_user: User,
) -> None:
    """BX shape: held 'Robin Ashford: X' exists; a plain restatement of X
    must not mint a second, unquarantined owner commitment."""
    from app.services.commitments import confirm_source_obligation

    due = _due()
    held = _commitment(
        mock_user, "Robin Ashford: Renew dental hygienist licence",
        due=due, status="suggested",
        data={"attribution_pending": True, "quarantined": True,
              "source_capture_id": str(uuid.uuid4())})
    session.add(held)
    capture = await _capture(session, mock_user, "calendar entry")
    claim = await _claim(session, mock_user, capture,
                         "Renew dental hygienist licence", due)
    await session.commit()
    record = await confirm_source_obligation(
        session, owner=mock_user.id, claim_id=claim.id)
    await session.commit()
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
    assert record.id == held.id
    # Quarantine not weakened: still held, never promoted by the twin.
    assert record.status == "suggested"
    assert (record.data or {}).get("attribution_pending") is True


# -------------------------------------- held mint vs existing plain copy

@pytest.mark.asyncio
async def test_track_owner_obligation_reuses_plain_copy_from_capture(
    session: AsyncSession, mock_user: User,
) -> None:
    """Plain copy minted before quarantine landed; the sweep's held mint
    must hold that row, not add a 'Robin Ashford: ...' twin."""
    from app.services.shared_device import track_owner_obligation

    due = _due()
    capture = await _capture(
        session, mock_user,
        f"Hi Robin Ashford, renew dental hygienist licence due {due}.",
        intent="Robin Ashford: Renew dental hygienist licence",
        actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55)
    plain = _commitment(
        mock_user, "Renew dental hygienist licence", due=due,
        data={"capture_ids": [str(capture.id)]})
    session.add(plain)
    await session.commit()

    tracked = await track_owner_obligation(session, capture, "regular")
    await session.commit()
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
    assert tracked is not None and tracked.id == plain.id
    assert (tracked.data or {}).get("attribution_pending") is True
    assert tracked.status == "suggested"


@pytest.mark.asyncio
async def test_track_owner_obligation_identity_match_across_captures(
    session: AsyncSession, mock_user: User,
) -> None:
    """Calendar held copy vs mail plain copy: same core title + due."""
    from app.services.shared_device import track_owner_obligation

    due = _due()
    plain = _commitment(mock_user, "Renew dental hygienist licence",
                        due=due, data={"capture_ids": [str(uuid.uuid4())]})
    session.add(plain)
    capture = await _capture(
        session, mock_user,
        f"Robin Ashford: Renew dental hygienist licence\n{due} 09:00",
        intent="Robin Ashford: Renew dental hygienist licence",
        actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55)
    await session.commit()

    tracked = await track_owner_obligation(session, capture, "regular")
    await session.commit()
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
    assert tracked is not None and tracked.id == plain.id
    assert (tracked.data or {}).get("attribution_pending") is True


@pytest.mark.asyncio
async def test_reconcile_matching_paraphrase_identity_and_context(
    session: AsyncSession, mock_user: User,
) -> None:
    """Auto-mint path: paraphrase + same due matches even when the
    reader's context wording differs; different due does not."""
    from types import SimpleNamespace

    from app.services.commitments import matching_capture_commitments

    due = _due()
    existing = _commitment(
        mock_user, "Chemistry titration lab report", due=due,
        data={"capture_ids": [str(uuid.uuid4())],
              "action_context": "Chemistry class"})
    session.add(existing)
    capture = await _capture(session, mock_user, "board photo")
    await session.commit()
    claim = SimpleNamespace(data={})
    matches = await matching_capture_commitments(
        session, capture=capture,
        title="Submit Chemistry titration lab report", claim=claim,
        context="Chem 12 period 2", due_date=due)
    assert [m.id for m in matches] == [existing.id]
    matches = await matching_capture_commitments(
        session, capture=capture,
        title="Submit Chemistry titration lab report", claim=claim,
        context="Chem 12 period 2", due_date=_due(17))
    assert matches == []


@pytest.mark.asyncio
async def test_bu_extraction_twin_paraphrase_mints_nothing(
    session: AsyncSession, mock_user: User,
) -> None:
    """BU double path: reader already tracks it under a paraphrase;
    BN extraction of the same capture must not add a suggested twin."""
    import json

    from app.services.model_layer import FakeModelClient
    from app.services.model_wiring import run_capture_extraction

    due = _due()
    day = datetime.fromisoformat(due).date()
    existing = _commitment(
        mock_user, "Chemistry titration lab report", due=due,
        data={"capture_ids": [str(uuid.uuid4())]})
    session.add(existing)
    capture = await _capture(
        session, mock_user,
        f"Submit Chemistry titration lab report due "
        f"{day.strftime('%B')} {day.day}",
        subject_kind="self")
    await session.commit()
    payload = json.dumps({"obligations": [{
        "title": "Submit Chemistry titration lab report",
        "status": "active",
        "date_phrase": f"{day.strftime('%B')} {day.day}",
        "date_candidates": [due], "uncertain": False,
        "quote": capture.text_content, "responsible_party": "self",
        "confidence": "certain"}]})
    result = await run_capture_extraction(
        session, capture, client=FakeModelClient(payload))
    await session.commit()
    assert result["suggested_created"] == 0
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_manual_entry_paraphrase_dedupes_and_held_stays_held(
    session: AsyncSession, mock_user: User,
) -> None:
    """Rescue/manual path: identity twin found; held row not promoted."""
    from app.services.capture_failures import add_manual_obligations

    due = _due()
    held = _commitment(
        mock_user, "Robin Ashford: Renew dental hygienist licence",
        due=due, status="suggested",
        data={"attribution_pending": True, "quarantined": True,
              "source_capture_id": str(uuid.uuid4())})
    session.add(held)
    capture = await _capture(session, mock_user, "unreadable photo",
                             kind="photo")
    await session.commit()
    results = await add_manual_obligations(session, capture, [{
        "title": "Renew dental hygienist licence", "due_date": due}])
    await session.commit()
    assert results[0]["created"] is False
    assert results[0]["commitment"].id == held.id
    assert held.status == "suggested"
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
