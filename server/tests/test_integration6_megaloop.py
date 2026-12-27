"""Megaloop INTEGRATION 6: impl-y subject walls x impl-z slow-time/
language/reminder-learning x impl-aa voice/OAuth/shape-inbox.

Synthetic only. Pins the decisions the merges had to make: Y's migration
renumbers 056->057 behind X, shape proposals inherit the capture's
partition (never mint self commitments from proxy captures, never
surface from sealed/unknown partitions), voice ask never speaks sealed
or unknown rows, the walled brief keeps the owner's language and
cadence highlights, sealed partitions teach reminder timing nothing,
and exit export/restore carries subjects + consent so a proxy record
never comes back as self.
"""

import io
import json
import re
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.models.subjects import Subject
from app.services import subjects as subj
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.anylife_surface import (
    accept_shape_proposal,
    scan_shape_proposals,
    surface_shape_proposals,
)
from app.services.client_grants import issue_grant
from app.services.commitment_shapes import validate_shape
from app.services.mcp_server import compile_context_brief
from app.services.retrieval import upsert_search_document
from app.services.shape_extraction import extract_shape_proposals, proposal_key
from app.services.voice_ask import voice_ask

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NOW = datetime(2027, 1, 4, 15, 0)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _owner(session: AsyncSession, name: str) -> User:
    user = User(username=name, hashed_password="x" * 60, is_active=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _baby(session: AsyncSession, owner: User) -> Subject:
    return await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Baby",
        kind="household", consent_basis="guardian",
        consent_note="parent recorded")


def test_migration_chain_single_head_057_behind_x_056():
    revisions = {}
    for path in VERSIONS.glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=]*=\s*["\']([^"\']+)["\']', text, re.M)
        down = re.search(
            r'^down_revision[^=]*=\s*(?:["\']([^"\']+)["\']|None)', text, re.M)
        if rev:
            assert rev.group(1) not in revisions, (
                f"duplicate revision {rev.group(1)}: "
                f"{revisions.get(rev.group(1))} vs {path.name}")
            revisions[rev.group(1)] = (path.name, down.group(1) if down else None)
    # X owns 056 (lineage perf); Y renumbered 056->057 behind it.
    assert revisions["056"] == ("056_lineage_perf.py", "055")
    assert revisions["057"] == ("057_subject_partitions.py", "056")
    # Integration-8 (impl-ai session revocation/device binding) is 058.
    assert revisions["058"] == (
        "058_session_revocation_and_device_binding.py", "057")
    downs = {down for _, down in revisions.values() if down}
    heads = sorted(set(revisions) - downs)
    # AY derived tagging is 059 (integration-11); CH device push
    # token is 060 (integration-15); CX recovery codes are 061
    # (integration-16), single head.
    assert revisions["059"] == ("059_derived_subject_tags.py", "058")
    assert revisions["060"] == ("060_device_push_token.py", "059")
    assert revisions["061"] == ("061_recovery_codes.py", "060")
    assert heads == ["061"], f"expected single head 061, got {heads}"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_shape_proposal_inherits_partition_and_sealing_stops_it(
        session: AsyncSession) -> None:
    owner = await _owner(session, "shape-walls")
    baby = await _baby(session, owner)
    proxy_cap = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=_now(),
        text_content="Give the baby vitamin D every 2 days.",
        subject_id=baby.id, subject_kind="other", subject_label="Baby",
        attribution_source="explicit")
    unknown_cap = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=_now(),
        text_content="Water the plants every 3 days.",
        subject_kind="unknown", attribution_source="explicit")
    session.add_all([proxy_cap, unknown_cap])
    await session.commit()

    # Unknown-attribution rows belong to no partition: no card.
    assert await surface_shape_proposals(session, unknown_cap) == []
    # Open proxy partition: card carries the partition, accept mints a
    # commitment inside it -- never a self commitment.
    cards = await surface_shape_proposals(session, proxy_cap)
    await session.commit()
    assert len(cards) == 1
    assert cards[0].payload["subject_id"] == str(baby.id)
    commitment, created = await accept_shape_proposal(
        session, owner.id, capture_id=proxy_cap.id,
        proposal_key_value=cards[0].payload["proposal_key"])
    assert created and commitment.subject_id == baby.id

    # Seal the partition: no new cards, scan hides it, accept refuses.
    await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    await session.commit()
    sealed_cap = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=_now(),
        text_content="Give the baby iron drops every 4 days.",
        subject_id=baby.id, subject_kind="other", subject_label="Baby",
        attribution_source="explicit")
    session.add(sealed_cap)
    await session.commit()
    assert await surface_shape_proposals(session, sealed_cap) == []
    assert await scan_shape_proposals(session, owner.id) == []
    proposal = extract_shape_proposals(sealed_cap.text_content)[0]
    key = proposal_key(sealed_cap.id, proposal["shape"], proposal["evidence"])
    with pytest.raises(ValueError, match="not open"):
        await accept_shape_proposal(
            session, owner.id, capture_id=sealed_cap.id, proposal_key_value=key)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_voice_ask_never_speaks_sealed_or_unknown(
        session: AsyncSession) -> None:
    owner = await _owner(session, "voice-walls")
    baby = await _baby(session, owner)
    caps = [
        Capture(user_id=owner.id, kind="note", status="ready",
                captured_at=_now(),
                text_content="selftoken dentist appointment notes"),
        Capture(user_id=owner.id, kind="note", status="ready",
                captured_at=_now(),
                text_content="babytoken feeding log entry",
                subject_id=baby.id, subject_kind="other",
                subject_label="Baby", attribution_source="explicit"),
        Capture(user_id=owner.id, kind="note", status="ready",
                captured_at=_now(),
                text_content="unknowntoken scale reading",
                subject_kind="unknown", attribution_source="explicit"),
    ]
    session.add_all(caps)
    await session.commit()
    for cap in caps:
        await upsert_search_document(
            session, source_type="capture", source_id=cap.id, title="note",
            content=cap.text_content, occurred_at=cap.captured_at,
            metadata={"owner_user_id": str(owner.id)})
    await session.commit()

    # Open partition the owner operates may answer; unknown never does.
    answer = await voice_ask(session, owner.id, question="babytoken feeding")
    assert "babytoken" in answer["spoken_text"]
    answer = await voice_ask(session, owner.id, question="unknowntoken scale")
    assert answer["abstained"] and "unknowntoken" not in answer["spoken_text"]

    # Sealed: voice is broadcast; the partition goes silent even to owner.
    await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    await session.commit()
    answer = await voice_ask(session, owner.id, question="babytoken feeding")
    assert answer["abstained"] and "babytoken" not in answer["spoken_text"]
    assert answer["citations"] == []
    # Self partition is unaffected.
    answer = await voice_ask(session, owner.id, question="selftoken dentist")
    assert "selftoken" in answer["spoken_text"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_walled_brief_keeps_language_and_cadence(
        session: AsyncSession) -> None:
    owner = await _owner(session, "brief-walls")
    baby = await _baby(session, owner)
    session.add(PlanningProfile(
        owner_user_id=owner.id, timezone="America/Vancouver",
        data={"language": "fr"}))
    session.add(Commitment(
        owner_user_id=owner.id, subject_id=baby.id,
        title="Renouveler le passeport du bébé", status="planned",
        data={"shape": validate_shape({
            "type": "interval", "every_minutes": 365 * 1440,
            "last_done_at": (NOW - timedelta(days=345)).isoformat(),
        })}))
    await session.commit()
    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="baby-app",
        scope_all_areas=True, subject_ids=[baby.id], capabilities=["read"])

    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=8000, now=NOW)
    assert brief["language"] == "fr"
    assert brief["language_source"] == "profile"
    entry = brief["open_commitments"][0]
    assert entry["subject_id"] == str(baby.id)
    assert entry["cadence"]["kind"] == "annual"
    highlights = "\n".join(brief["highlights"])
    assert "Renouveler le passeport du bébé" in highlights
    assert "chaque année" in highlights


@pytest.mark.asyncio
@pytest.mark.integration
async def test_exit_round_trip_preserves_partitions_and_consent(
        session: AsyncSession) -> None:
    owner = await _owner(session, "exit-walls")
    baby = await _baby(session, owner)
    session.add_all([
        Capture(user_id=owner.id, kind="note", status="ready",
                captured_at=_now(), text_content="self note"),
        Capture(user_id=owner.id, kind="note", status="ready",
                captured_at=_now(), text_content="baby feeding log",
                subject_id=baby.id, subject_kind="other",
                subject_label="Baby", attribution_source="explicit"),
        Commitment(owner_user_id=owner.id, title="Baby vaccine",
                   status="planned", subject_id=baby.id, data={}),
    ])
    await session.commit()
    # Seal before export: consent state must restore as recorded.
    await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    await session.commit()

    archive = await build_account_export_zip(session, owner)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        subjects = json.loads(bundle.read("subjects.json"))
        manifest = json.loads(bundle.read("manifest.json"))
    assert manifest["counts"]["subjects"] == 1
    assert subjects[0]["consent_status"] == "revoked"
    assert subjects[0]["consent_basis"] == "guardian"

    restored = await _owner(session, "exit-walls-restored")
    summary = await import_account_export(session, restored, archive)
    await session.commit()
    assert summary["subjects"] == 1

    restored_subjects = list((await session.execute(
        select(Subject).where(Subject.owner_user_id == restored.id)
    )).scalars())
    assert len(restored_subjects) == 1
    partition = restored_subjects[0]
    assert partition.id != baby.id  # remapped, never reused
    assert partition.consent_status == "revoked"
    caps = list((await session.execute(
        select(Capture).where(Capture.user_id == restored.id)
    )).scalars())
    by_text = {cap.text_content: cap for cap in caps}
    assert by_text["baby feeding log"].subject_id == partition.id
    assert by_text["baby feeding log"].subject_kind == "other"
    assert by_text["self note"].subject_id is None
    commits = list((await session.execute(
        select(Commitment).where(Commitment.owner_user_id == restored.id)
    )).scalars())
    assert commits[0].subject_id == partition.id
    assert uuid.UUID(str(commits[0].subject_id)) == partition.id
