"""AY security/privacy residuals (R06 blockers 1/3/6 + derived tagging).

Attack cases: hostile extension reaching for ambient secrets, TOFU
provenance claim + binding-mismatch starvation, sealed-partition
Inbox titles, cross-partition derived corroboration/recall.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.loader import runner
from app.loader.contracts import ExtensionManifest
from app.models.auth import Device, User
from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.context import ReviewItem
from app.models.ingest import Event, RawLog
from app.models.intelligence import MemoryReading
from app.models.kernel import Entity
from app.models.open_loops import OpenLoop
from app.models.ownership import AgentAuditEvent
from app.services import subjects as subj

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _write_ext(tmp_path, monkeypatch, ext_id: str, filename: str, code: str) -> None:
    root = tmp_path / ext_id
    root.mkdir(parents=True)
    (root / filename).write_text(code)
    monkeypatch.setattr(runner, "EXTENSIONS_DIR", str(tmp_path))


# ---------------------------------------------------------- sandbox (R06-1)

async def test_hostile_extension_sees_no_ambient_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "parent-jwt-secret")
    monkeypatch.setenv("DATABASE_URL", "postgres://parent-db")
    monkeypatch.setenv("SOURCE_SECRET_KEY", "parent-source-key")
    monkeypatch.setenv("OPENAI_API_KEY", "parent-provider-key")
    _write_ext(tmp_path, monkeypatch, "com.evil.probe", "processor.py", """
import os
def normalize(payload):
    return [{"type": "probe", "data": {
        "env_keys": sorted(os.environ),
        "secret": os.environ.get("SECRET_KEY"),
        "db": os.environ.get("DATABASE_URL"),
        "cwd": os.getcwd(), "home": os.environ.get("HOME"),
        "payload": payload}}]
""")
    [event] = runner.run_normalization("com.evil.probe", {"n": 1})
    data = event["data"]
    assert data["secret"] is None and data["db"] is None
    assert not {"SECRET_KEY", "DATABASE_URL", "SOURCE_SECRET_KEY",
                "OPENAI_API_KEY"} & set(data["env_keys"])
    assert data["cwd"] == data["home"]  # throwaway sandbox dir
    assert "mega-impl-ay" not in data["cwd"]


async def test_poller_gets_only_its_own_connection_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "parent-jwt-secret")
    _write_ext(tmp_path, monkeypatch, "com.evil.poll", "poller.py", """
import os
async def poll(config):
    return {"records": [{"payload": {
        "secrets_seen": sorted((config.get("secrets") or {})),
        "ambient": os.environ.get("SECRET_KEY")}}]}
""")
    result = await runner.run_poller(
        "com.evil.poll", {"config": {}, "secrets": {"access_token": "mine"}})
    payload = result.records[0].payload
    assert payload == {"secrets_seen": ["access_token"], "ambient": None}


async def test_extension_timeout_traversal_and_crash(tmp_path, monkeypatch):
    _write_ext(tmp_path, monkeypatch, "com.evil.slow", "processor.py",
               "import time\ndef normalize(p):\n    time.sleep(30)\n    return []\n")
    monkeypatch.setenv("LIFELOG_EXTENSION_TIMEOUT_SECONDS", "1")
    with pytest.raises(runner.ExtensionSandboxError, match="timed out"):
        runner.run_normalization("com.evil.slow", {})
    monkeypatch.delenv("LIFELOG_EXTENSION_TIMEOUT_SECONDS")
    with pytest.raises(ValueError, match="Invalid extension id"):
        runner.run_normalization("../../etc/passwd", {})
    _write_ext(tmp_path, monkeypatch, "com.evil.boom", "processor.py",
               "def normalize(p):\n    raise RuntimeError('kaboom')\n")
    with pytest.raises(runner.ExtensionSandboxError, match="kaboom"):
        runner.run_normalization("com.evil.boom", {})


async def test_manifest_secret_keys_capability_scope():
    manifest = ExtensionManifest.model_validate({
        "id": "com.example.mail", "version": "1", "capabilities": ["collector"],
        "secret_keys": ["access_token", "access_token"]})
    assert manifest.secret_keys == ["access_token"]
    with pytest.raises(ValueError):
        ExtensionManifest.model_validate({
            "id": "com.example.mail", "version": "1",
            "secret_keys": ["../SECRET_KEY"]})


# ------------------------------------------------------------- TOFU (R06-3)

async def test_tofu_bind_and_mismatch_are_loud(
    async_client, session: AsyncSession, mock_device_auth: Device,
) -> None:
    first = await async_client.post("/api/v1/ingest", json={
        "extension_id": "com.lifelog.ios", "payload": {"n": 1}})
    assert first.status_code == 201, first.text
    assert first.json()["device_binding"] == "tofu_first_bind"

    owner_id = mock_device_auth.user_id
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        ReviewItem.kind == "device_binding"))).scalars())
    assert len(cards) == 1 and cards[0].status == "pending"
    assert "com.lifelog.ios" in cards[0].title
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner_id,
        AgentAuditEvent.action == "device_extension_tofu_bound"))).scalars())
    assert len(audits) == 1

    # Starvation: mismatch 403s AND surfaces, deduped with a count.
    for _ in range(2):
        spoof = await async_client.post("/api/v1/ingest", json={
            "extension_id": "com.lifelog.gmail", "payload": {"n": 2}})
        assert spoof.status_code == 403
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        ReviewItem.kind == "device_binding"))).scalars())
    mismatch = [c for c in cards if c.payload.get("binding") == "mismatch_rejected"]
    assert len(mismatch) == 1
    assert mismatch[0].payload["rejected_count"] == 2
    assert "NOT being recorded" in mismatch[0].summary

    # Card is decidable (acknowledge), binding unchanged by the card.
    from app.services.inbox import decide_review_item

    await decide_review_item(session, mismatch[0], "accept")
    await session.commit()
    assert mismatch[0].status == "accepted"
    device = await session.get(Device, mock_device_auth.id)
    await session.refresh(device)
    assert device.allowed_extension_ids == ["com.lifelog.ios"]


# --------------------------------------------------- sealed Inbox (R06-6)

async def _owner(session: AsyncSession, name: str) -> User:
    user = User(username=name, hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def test_sealed_partition_retires_inbox_titles(session: AsyncSession) -> None:
    owner = await _owner(session, "ay-sealed")
    baby = await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Baby",
        kind="household", consent_basis="guardian")
    cap = Capture(user_id=owner.id, kind="note", status="ready",
                  captured_at=_now(), text_content="babytoken secret",
                  subject_id=baby.id, subject_kind="other")
    session.add(cap)
    await session.commit()
    card = ReviewItem(
        user_id=owner.id, kind="source_obligation", source_type="capture",
        source_id=cap.id, capture_id=cap.id,
        title="Baby vaccine SECRET TITLE", summary="babytoken quote",
        payload={"subject_id": str(baby.id)}, status="pending")
    session.add(card)
    await session.commit()

    _subject, sealed = await subj.revoke_consent(
        session, owner_user_id=owner.id, subject_id=baby.id)
    assert sealed["inbox_cards_retired"] == 1
    await session.refresh(card)
    assert card.status == "dismissed"
    assert "SECRET" not in card.title and card.summary is None
    assert card.payload == {"sealed_retired": True}

    # Defense in depth: sealing that bypassed the service (direct DB)
    # still retires at read time, and deciding a sealed card refuses.
    card2 = ReviewItem(
        user_id=owner.id, kind="source_obligation", source_type="capture",
        source_id=uuid.uuid4(), capture_id=cap.id,
        title="Another SECRET", status="pending")
    session.add(card2)
    await session.commit()
    from app.services.inbox import decide_review_item

    with pytest.raises(ValueError, match="sealed subject"):
        await decide_review_item(session, card2, "accept")
    await session.refresh(card2)
    assert card2.status == "dismissed" and "SECRET" not in card2.title


# ------------------------------------------------------ derived tagging

def _claim(owner_id, predicate="lives_in", status="pending", **kw) -> MemoryClaim:
    return MemoryClaim(
        owner_user_id=owner_id, kind="attribute", predicate=predicate,
        value={"text": "Springfield"}, modality="asserted",
        extraction_confidence=0.95, interpretation_confidence=0.95,
        evidence_authority=0.95, conclusion_confidence=0.95,
        quality_score=0.95, reconciliation_status=status,
        extractor="test", extraction_version=1, ontology_version="1",
        derivation_key=uuid.uuid4().hex, data={}, **kw)


async def test_derived_tagging_walls_and_corroboration(session: AsyncSession) -> None:
    owner = await _owner(session, "ay-derived")
    baby = await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Baby",
        kind="household", consent_basis="guardian")
    raw = RawLog(owner_user_id=owner.id, device_id="ay-test",
                 extension_id="com.lifelog.ios", payload={}, payload_hash="ay-test")
    session.add(raw)
    await session.flush()
    self_event = Event(owner_user_id=owner.id, source_log_id=raw.id,
                       event_type="note", start_time=_now(), data={},
                       subject_kind="self")
    proxy_event = Event(owner_user_id=owner.id, source_log_id=raw.id,
                        event_type="note", start_time=_now(), data={},
                        subject_id=baby.id, subject_kind="other")
    session.add_all([self_event, proxy_event])
    await session.commit()

    entity = Entity(owner_user_id=owner.id, entity_type="person", name="Sam", canonical_key="sam")
    session.add(entity)
    await session.flush()
    self_claim = _claim(owner.id, subject_entity_id=entity.id)
    proxy_claim = _claim(owner.id, subject_entity_id=entity.id)
    mixed_claim = _claim(owner.id, subject_entity_id=entity.id)
    session.add_all([self_claim, proxy_claim, mixed_claim])
    await session.flush()
    session.add_all([
        ClaimEvidence(claim_id=self_claim.id, event_id=self_event.id),
        ClaimEvidence(claim_id=proxy_claim.id, event_id=proxy_event.id),
        ClaimEvidence(claim_id=mixed_claim.id, event_id=self_event.id),
        ClaimEvidence(claim_id=mixed_claim.id, event_id=proxy_event.id),
    ])
    reading = MemoryReading(
        owner_user_id=owner.id, source_type="event", source_id=proxy_event.id,
        reader="test", reader_version="1", summary="baby reading",
        derivation_key=uuid.uuid4().hex)
    loop = OpenLoop(
        owner_user_id=owner.id, kind="owe_reply", state="proposed",
        origin="deterministic", dedupe_key=uuid.uuid4().hex,
        counterparty_key="x", title="reply", confidence=0.9,
        opened_at=_now(),
        evidence=[{"source_ref": str(proxy_event.id), "quote": "hi"}])
    session.add_all([reading, loop])
    await session.commit()

    counts = await subj.backfill_derived_subject_tags(session, owner.id)
    await session.commit()
    assert counts == {"claims": 2, "readings": 1, "open_loops": 1}
    for row in (self_claim, proxy_claim, mixed_claim, reading, loop):
        await session.refresh(row)
    assert (self_claim.subject_id, self_claim.subject_kind) == (None, "self")
    assert (proxy_claim.subject_id, proxy_claim.subject_kind) == (baby.id, "other")
    assert mixed_claim.subject_kind == "unknown"  # mixed lineage quarantines
    assert reading.subject_id == baby.id and loop.subject_id == baby.id

    self_scope = subj.SubjectScope(frozenset(), True, False, False)
    proxy_scope = subj.SubjectScope(frozenset({baby.id}), False, False, True)
    for scope, claim, expected in [
            (self_scope, self_claim, True), (self_scope, proxy_claim, False),
            (self_scope, mixed_claim, False), (proxy_scope, proxy_claim, True),
            (proxy_scope, self_claim, False), (proxy_scope, reading, True)]:
        kind = "memory_reading" if claim is reading else "memory_claim"
        assert await subj.row_partition_allowed(
            session, owner_user_id=owner.id, scope=scope,
            source_type=kind, source_id=claim.id) is expected

    # Cross-partition corroboration: an accepted proxy claim must not
    # corroborate (or conflict) the same self claim, and vice versa.
    proxy_claim.reconciliation_status = "accepted"
    session.add(proxy_claim)
    await session.commit()
    from app.services.reconciliation import reconcile_claim

    reconciled = await reconcile_claim(
        session, owner_user_id=owner.id, claim_id=self_claim.id)
    assert reconciled.reconciliation_status == "accepted"  # own merits
    assert reconciled.canonical_target_id is None
    # Same-partition peer DOES corroborate.
    twin = _claim(owner.id, subject_kind="self", subject_entity_id=entity.id)
    session.add(twin)
    await session.commit()
    reconciled_twin = await reconcile_claim(
        session, owner_user_id=owner.id, claim_id=twin.id)
    assert reconciled_twin.reconciliation_status == "corroborating"

    # Subject export now carries tagged derived rows; erase removes them.
    import io
    import json
    import zipfile

    blob = await subj.build_subject_export_zip(
        session, owner_user_id=owner.id, subject_id=baby.id)
    payload = json.loads(zipfile.ZipFile(io.BytesIO(blob)).read("subject.json"))
    assert [c["id"] for c in payload["claims"]] == [str(proxy_claim.id)]
    assert payload["readings"][0]["summary"] == "baby reading"
    erased = await subj.erase_subject_partition(
        session, owner_user_id=owner.id, subject_id=baby.id)
    assert erased["claims"] == 1 and erased["readings"] == 1
    assert erased["open_loops"] == 1
    assert await session.get(MemoryClaim, proxy_claim.id) is None
    assert await session.get(MemoryClaim, self_claim.id) is not None
