"""DS: exit/consent state round-trips export -> wipe -> restore.

DI ratification + lane switches live in agent_audit_events, DL sensitive
consent on PlanningProfile, DH attribution across captures/commitments/
cards/owner aliases, sealed subjects, forget tombstones, revocations.
None of that may be lost -- or reversed -- by a restore. The diff
snapshot below is the contract: consent surfaces before export must
equal consent surfaces after restore into a fresh account.
Synthetic only.
"""

import hashlib
import io
import json
import uuid
import zipfile
from datetime import datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture, CaptureTombstone
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import ForgetTombstone
from app.models.retrieval import SearchDocument
from app.models.subjects import Subject
from app.services.account_export import build_account_export_zip
from app.services.account_import import ImportRejected, import_account_export
from app.services.amendments import sensitive_consent, set_sensitive_consent
from app.services.client_grants import issue_grant
from app.services.forget_tombstones import record_tombstones
from app.services.model_lanes import resolve_lanes, set_lane_switch, set_ratification
from app.services.shared_device import load_owner_labels, remember_owner_label

NOW = datetime(2027, 1, 4, 12, 0)
FLAGS = ("MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
         "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
         "MODEL_ASK_PIPELINE_ENABLED")


@pytest.fixture(autouse=True)
def _auto_env(monkeypatch):
    for flag in FLAGS:
        monkeypatch.setattr(settings, flag, None)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)


async def _user(session, name):
    user = User(username=f"{name}-{uuid.uuid4().hex[:8]}",
                hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    return user


async def _snapshot(session, user):
    """Consent/attribution surfaces, keyed by stable names not ids."""
    lanes = await resolve_lanes(session, user.id)
    subjects = list((await session.execute(select(Subject).where(
        Subject.owner_user_id == user.id))).scalars())
    slug_by_id = {s.id: s.slug for s in subjects}
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == user.id))).scalars())
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id))).scalars())
    labels = await load_owner_labels(session, user)
    return {
        "ratified": lanes["ratified"],
        "lanes_enabled": {k: v["enabled"] for k, v in lanes["lanes"].items()},
        "lanes_switched_off": sorted(
            k for k, v in lanes["lanes"].items() if v["switch"] is False),
        "sensitive_consent": await sensitive_consent(session, user.id),
        "subjects": {s.slug: s.consent_status for s in subjects},
        "captures": {
            c.intent: {
                "actor_kind": c.actor_kind, "actor_label": c.actor_label,
                "subject_kind": c.subject_kind,
                "subject_label": c.subject_label,
                "subject_slug": slug_by_id.get(c.subject_id),
                "attribution_source": c.attribution_source,
                "attribution_confidence": c.attribution_confidence,
                "attribution_weak": (c.context_hints or {}).get(
                    "attribution_weak"),
                "attribution_proposal": (c.context_hints or {}).get(
                    "attribution_proposal"),
            } for c in captures},
        "commitments": {
            c.title: {
                "status": c.status,
                "subject_slug": slug_by_id.get(c.subject_id),
                "held": {k: (c.data or {}).get(k) for k in (
                    "attribution_pending", "quarantined", "held_reason",
                    "attribution_confirmed")},
            } for c in commitments},
        "cards": {(c.kind, c.title): c.status for c in cards},
        "owner_aliases": sorted(
            label for label in labels if label != user.username),
        "capture_tombstones": sorted(
            r.key_hash for r in (await session.execute(
                select(CaptureTombstone).where(
                    CaptureTombstone.user_id == user.id))).scalars()),
        "forget_tombstones": sorted(
            (r.kind, r.key_hash) for r in (await session.execute(
                select(ForgetTombstone).where(
                    ForgetTombstone.owner_user_id == user.id))).scalars()),
        "suppressions": sorted(
            r.pattern for r in (await session.execute(
                select(SuppressedTopic).where(
                    SuppressedTopic.owner_user_id == user.id))).scalars()),
    }


async def _seed(session, owner):
    # DI: ratify, switch one lane off, revoke, re-ratify (off survives).
    await set_ratification(session, owner.id, ratified=True)
    await set_lane_switch(session, owner.id, lane="brief_phrasing",
                          enabled=False)
    await set_ratification(session, owner.id, ratified=False)
    await set_ratification(session, owner.id, ratified=True)
    # DL: one category on, one granted then revoked.
    await set_sensitive_consent(session, owner.id,
                                {"health": True, "finances": True})
    await set_sensitive_consent(session, owner.id, {"finances": False})
    # DH: learned owner alias.
    await remember_owner_label(session, owner.id, "Sammy")
    subjects = {}
    for slug, status in (("kid", "granted"), ("ex", "revoked"),
                         ("done", "ended")):
        subject = Subject(owner_user_id=owner.id, slug=slug,
                          display_name=slug.title(), kind="proxy",
                          consent_status=status,
                          consent_basis="guardian" if status == "granted"
                          else None,
                          ended_at=NOW if status == "ended" else None)
        session.add(subject)
        subjects[slug] = subject
    await session.flush()

    def capture(intent, **kw):
        row = Capture(user_id=owner.id, kind="note", status="ready",
                      captured_at=NOW, timezone="UTC", intent=intent,
                      text_content=f"{intent} text", **kw)
        session.add(row)
        return row

    weak = capture(
        "weak", actor_kind="owner", subject_kind="self",
        attribution_source="inferred", attribution_confidence=0.69,
        context_hints={"attribution_weak": {
            "reason": "shared_source", "about_label": "Maya",
            "inference_ceiling": 0.69,
            "seeds_personal_structure": False}})
    held = capture(
        "held", actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.4,
        context_hints={"attribution_proposal": {
            "guessed_label": "Sammy", "reason": "textual_cue"}})
    capture("explicit-other", actor_kind="other", actor_label="Robin",
            subject_kind="other", subject_label="Robin",
            attribution_source="explicit", attribution_confidence=1.0)
    sealed_cap = capture("sealed", subject_id=subjects["ex"].id,
                         subject_kind="other", subject_label="Ex")
    capture("granted-subject", subject_id=subjects["kid"].id,
            subject_kind="other", subject_label="Kid")
    commitments = [
        Commitment(owner_user_id=owner.id, title="held due",
                   status="suggested", due_at=NOW + timedelta(days=1),
                   data={"attribution_pending": True, "quarantined": True,
                         "held_reason": "shared-device attribution "
                                        "unconfirmed",
                         "capture_ids": []}),
        Commitment(owner_user_id=owner.id, title="sealed due",
                   status="planned", due_at=NOW + timedelta(days=2),
                   subject_id=subjects["ex"].id, data={}),
        Commitment(owner_user_id=owner.id, title="mine due",
                   status="planned", due_at=NOW + timedelta(days=2),
                   data={}),
    ]
    session.add_all(commitments)
    await session.flush()
    commitments[0].data = {**commitments[0].data,
                           "capture_ids": [str(held.id)]}
    session.add(commitments[0])
    cards = [
        # Pending DH pile card: source_id is a random pile id, in no
        # other table -- restore must not drop it as unmapped.
        ReviewItem(user_id=owner.id, kind="attribution_correction",
                   source_type="attribution_pile", source_id=uuid.uuid4(),
                   title="Are these yours? 1 held item addressed to Sammy",
                   payload={"group_key": "sammy", "guessed_label": "Sammy",
                            "capture_ids": [str(held.id)],
                            "owner_held_items": [{"title": "held due"}],
                            "audience": "owner"},
                   status="pending", priority="high"),
        # Dismissed pile: do-not-reask decision has no other carrier.
        ReviewItem(user_id=owner.id, kind="attribution_correction",
                   source_type="attribution_pile", source_id=uuid.uuid4(),
                   title="Are these yours? 1 held item from a shared source",
                   payload={"group_key": "__shared__",
                            "capture_ids": [str(weak.id)]},
                   status="dismissed", priority="high"),
        # Pending card about a sealed subject: must not resurrect.
        ReviewItem(user_id=owner.id, kind="source_obligation",
                   source_type="capture", source_id=sealed_cap.id,
                   capture_id=sealed_cap.id, title="sealed card title",
                   payload={"subject_id": str(subjects["ex"].id)},
                   status="pending"),
    ]
    session.add_all(cards)
    session.add(CaptureTombstone(
        user_id=owner.id,
        key_hash=hashlib.sha256(b"erased-offline-1").hexdigest()))
    session.add(SuppressedTopic(owner_user_id=owner.id, pattern="crypto"))
    await record_tombstones(session, owner.id, "structure_derivation",
                            ["inference:forgotten:ds"])
    await session.commit()
    return subjects


@pytest.mark.asyncio
@pytest.mark.integration
async def test_consent_state_round_trip_diff(session: AsyncSession):
    owner = await _user(session, "ds-owner")
    await _seed(session, owner)
    _grant, token = await issue_grant(
        session, owner_user_id=owner.id, name="ds-client",
        scope_all_areas=True, capabilities=["read"], expires_in_days=7)
    await session.commit()
    before = await _snapshot(session, owner)

    archive = await build_account_export_zip(session, owner)
    assert token.encode() not in archive

    restored = await _user(session, "ds-restored")
    summary = await import_account_export(session, restored, archive)
    await session.commit()
    after = await _snapshot(session, restored)

    # The one intentional diff: a pending card about a sealed subject
    # is retired by sealing, not restored as an actionable card.
    before["cards"].pop(("source_obligation", "sealed card title"))
    assert after == before, summary
    assert summary["model_lanes_ratified"] is True
    assert summary["grants_not_restored"] == 1
    # Revoke: no grant row comes back, token stays dead.
    assert list((await session.execute(select(ClientAccessGrant).where(
        ClientAccessGrant.owner_user_id == restored.id))).scalars()) == []
    # Sealed: no reminder recreated, no search projection rebuilt.
    sealed_commitment = await session.scalar(select(Commitment).where(
        Commitment.owner_user_id == restored.id,
        Commitment.title == "sealed due"))
    assert await session.scalar(select(Notification).where(
        Notification.commitment_id == sealed_commitment.id)) is None
    sealed_capture = await session.scalar(select(Capture).where(
        Capture.user_id == restored.id, Capture.intent == "sealed"))
    assert await session.scalar(select(SearchDocument).where(
        SearchDocument.source_id == sealed_capture.id)) is None
    # Sanity: the owner's own reminder/search do come back.
    mine = await session.scalar(select(Commitment).where(
        Commitment.owner_user_id == restored.id,
        Commitment.title == "mine due"))
    assert await session.scalar(select(Notification).where(
        Notification.commitment_id == mine.id)) is not None


def _rewrite_zip(archive: bytes, mutate) -> bytes:
    with zipfile.ZipFile(io.BytesIO(archive)) as zin:
        payloads = {name: zin.read(name) for name in zin.namelist()}
    mutate(payloads)
    manifest = json.loads(payloads["manifest.json"])
    manifest["files"] = {
        name: {"bytes": len(data),
               "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in payloads.items() if name != "manifest.json"}
    payloads["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for name, data in payloads.items():
            zout.writestr(name, data)
    return out.getvalue()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_restore_never_reverses_revoked_consent(session: AsyncSession):
    """Archive says revoked/off; target pre-consented. Archive wins."""
    owner = await _user(session, "ds-revoked")
    await set_ratification(session, owner.id, ratified=True)
    await set_lane_switch(session, owner.id, lane="ask_pipeline",
                          enabled=False)
    await set_ratification(session, owner.id, ratified=False)
    await set_sensitive_consent(session, owner.id, {"health": True})
    await set_sensitive_consent(session, owner.id, {"health": False})
    await session.commit()
    archive = await build_account_export_zip(session, owner)

    target = await _user(session, "ds-target")
    await set_ratification(session, target.id, ratified=True)
    await set_sensitive_consent(session, target.id, {"health": True})
    await remember_owner_label(session, target.id, "Mallory")
    await session.commit()

    await import_account_export(session, target, archive)
    await session.commit()
    lanes = await resolve_lanes(session, target.id)
    assert lanes["ratified"] is False
    assert not any(v["enabled"] for v in lanes["lanes"].values())
    # Lane switched off before revocation stays off on re-ratification.
    assert lanes["lanes"]["ask_pipeline"]["switch"] is False
    assert (await sensitive_consent(session, target.id))["health"] is False
    labels = await load_owner_labels(session, target)
    assert "Mallory" not in labels


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legacy_archive_without_consent_state_fails_closed(
        session: AsyncSession):
    owner = await _user(session, "ds-legacy")
    await _seed(session, owner)
    archive = await build_account_export_zip(session, owner)
    legacy = _rewrite_zip(
        archive, lambda p: p.pop("consent_state.json", None))

    target = await _user(session, "ds-legacy-target")
    await set_ratification(session, target.id, ratified=True)
    await set_sensitive_consent(session, target.id, {"health": True})
    await remember_owner_label(session, target.id, "Mallory")
    await session.commit()

    summary = await import_account_export(session, target, legacy)
    await session.commit()
    lanes = await resolve_lanes(session, target.id)
    assert lanes["ratified"] is False
    assert not any(v["enabled"] for v in lanes["lanes"].values())
    assert not any((await sensitive_consent(session, target.id)).values())
    assert "Mallory" not in await load_owner_labels(session, target)
    assert any("consent" in note for note in summary["skipped"])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_malformed_consent_state_rejected(session: AsyncSession):
    owner = await _user(session, "ds-malformed")
    await set_ratification(session, owner.id, ratified=True)
    await session.commit()
    archive = await build_account_export_zip(session, owner)

    def poison(payloads):
        state = json.loads(payloads["consent_state.json"])
        state["sensitive_consent"]["not_a_category"] = True
        payloads["consent_state.json"] = json.dumps(state).encode()

    target = await _user(session, "ds-malformed-target")
    with pytest.raises(ImportRejected):
        await import_account_export(
            session, target, _rewrite_zip(archive, poison))
    await session.rollback()
    lanes = await resolve_lanes(session, target.id)
    assert lanes["ratified"] is False
