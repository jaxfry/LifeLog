"""CE security/privacy residuals (cycle 15, R06/R10).

Encrypted-by-default export, forget residue verification receipt,
sandbox same-uid mitigations, egress ledger visibility, revoke-all,
sealed-partition notification retirement.
"""

import json
import pathlib
import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.loader import runner
from app.loader.contracts import ExtensionManifest, validate_extension_manifest
from app.models.auth import Device, User
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.services import subjects as subj
from app.services.audit import record_audit
from app.services.conversation_scrub import verify_forget_residue
from app.services.encrypted_export import is_encrypted_export
from app.services.extension_runtime import sandbox_secrets

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

PASS = "ce-export-passphrase"


# ------------------------------------------------- export default (R06-2)

async def test_export_encrypted_by_default(
        async_client: AsyncClient, mock_user: User, session: AsyncSession):
    # No passphrase, no opt-in: refuse, never silently plaintext.
    refused = await async_client.get("/api/v1/account/export")
    assert refused.status_code == 400, refused.text
    assert "encrypted by default" in refused.text
    # encrypted=false alone is not enough either (unit-level: the
    # endpoint is rate-limited to 3/min).
    from app.services.encrypted_export import (
        EncryptedExportError,
        resolve_export_encryption,
    )
    with pytest.raises(EncryptedExportError, match="confirm_plaintext"):
        resolve_export_encryption(False)
    assert resolve_export_encryption(
        False, confirm_plaintext=True) is False
    assert resolve_export_encryption(None, passphrase_present=True) is True
    # Passphrase alone (no encrypted param) = encrypted default.
    exported = await async_client.get(
        "/api/v1/account/export",
        headers={"X-LifeLog-Export-Passphrase": PASS})
    assert exported.status_code == 200, exported.text
    assert is_encrypted_export(exported.content)
    assert exported.headers["x-lifelog-export-encryption"] == \
        "scrypt-aes-256-gcm"
    # Explicit double opt-in still yields the plain anti-lock-in ZIP.
    plain = await async_client.get(
        "/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert plain.status_code == 200, plain.text
    assert plain.headers["content-type"] == "application/zip"
    assert not is_encrypted_export(plain.content)
    # Both exports audit-logged, content-free, encryption state named.
    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "account_exported"))).scalars())
    assert sorted(r.detail["encrypted"] for r in rows) == [False, True]
    assert [r.detail["plaintext_confirmed"] for r in rows
            if not r.detail["encrypted"]] == [True]


async def test_subject_export_encrypted_by_default(
        async_client: AsyncClient, mock_user: User):
    created = await async_client.post("/api/v1/subjects", json={
        "display_name": "Mum", "kind": "proxy",
        "consent_basis": "subject_direct"})
    assert created.status_code == 201, created.text
    subject_id = created.json()["id"]
    refused = await async_client.get(f"/api/v1/subjects/{subject_id}/export")
    assert refused.status_code == 400, refused.text
    exported = await async_client.get(
        f"/api/v1/subjects/{subject_id}/export",
        headers={"X-LifeLog-Export-Passphrase": PASS})
    assert exported.status_code == 200, exported.text
    assert is_encrypted_export(exported.content)


# ------------------------------------------- forget verification (R10-3)

async def test_verify_forget_residue_receipt(
        session: AsyncSession, mock_user: User):
    canary = "CANARY-CE-9f27-distinctive-token"
    clean = await verify_forget_residue(
        session, mock_user.id, needles={canary})
    assert clean["verified"] is True and clean["residual_total"] == 0
    assert "captures" in clean["classes_checked"]
    # Plant residue in a derived class: receipt must catch it, by
    # class and count only (never echoing the matched text).
    session.add(Notification(
        owner_user_id=mock_user.id, kind="reminder",
        title=f"remember {canary}", status="pending",
        scheduled_for=datetime.now(UTC).replace(tzinfo=None)))
    await session.commit()
    dirty = await verify_forget_residue(
        session, mock_user.id, needles={canary})
    assert dirty["verified"] is False
    assert dirty["residual_rows"] == {"Notification": 1}
    assert canary not in json.dumps(dirty)
    # No distinctive needle = unmeasurable, never a false pass.
    unknown = await verify_forget_residue(
        session, mock_user.id, needles={"the"})
    assert unknown["verified"] is None


async def test_commitment_forget_carries_verification_receipt(
        session: AsyncSession, mock_user: User):
    from app.services.commitment_forget import forget_commitment

    commitment = Commitment(
        owner_user_id=mock_user.id,
        title="Submit CANARY-CE-commitment-41 form")
    session.add(commitment)
    await session.commit()
    result = await forget_commitment(session, mock_user.id, commitment.id)
    assert result is not None
    receipt = result["residue_verification"]
    assert receipt["verified"] is True, receipt
    assert any("source_capture_retained" in line
               for line in result["residue_disclosure"])


# ------------------------------------------------ sandbox mitigations

def _manifest(secret_keys):
    data = {"id": "com.example.x", "version": "1", "api_version": "2",
            "capabilities": ["collector"]}
    if secret_keys is not Ellipsis:
        data["secret_keys"] = secret_keys
    return ExtensionManifest.model_validate(data)


async def test_sandbox_secrets_never_cross_long_lived():
    secrets = {"access_token": "short", "refresh_token": "long",
               "client_secret": "cs", "oauth_client_secret": "ocs",
               "api_key": "k", "oauth_pending": "pkce"}
    # Declared access_token only.
    assert sandbox_secrets(secrets, _manifest(["access_token"])) == \
        {"access_token": "short"}
    # Declared [] = none cross (distinct from undeclared).
    assert sandbox_secrets(secrets, _manifest([])) == {}
    # Undeclared legacy: this connection's keys, minus long-lived
    # and reserved broker state.
    assert sandbox_secrets(secrets, _manifest(Ellipsis)) == \
        {"access_token": "short", "api_key": "k"}
    # Declaring a long-lived key does not widen past the strip.
    assert sandbox_secrets(
        secrets, _manifest(["refresh_token", "access_token"])) == \
        {"access_token": "short"}


async def test_bundled_manifests_all_declare_secret_keys():
    root = pathlib.Path(__file__).parent.parent / "extensions"
    manifests = sorted(root.glob("*/manifest.json"))
    assert manifests
    for path in manifests:
        data = json.loads(path.read_text())
        assert "secret_keys" in data, f"{path} does not declare secret_keys"
        manifest = validate_extension_manifest(data)
        assert manifest.secret_keys is not None
        assert not {"refresh_token", "client_secret"} & set(
            manifest.secret_keys)


async def test_proxy_credentials_stripped_and_normalizer_offline(
        tmp_path, monkeypatch):
    assert runner._strip_proxy_credentials(
        "http://user:s3cret@proxy.example:8080") == \
        "http://proxy.example:8080"
    assert runner._strip_proxy_credentials(
        "http://proxy.example:8080") == "http://proxy.example:8080"
    monkeypatch.setenv("HTTPS_PROXY", "http://user:s3cret@proxy.example:8080")
    ext = tmp_path / "com.evil.proxy"
    ext.mkdir(parents=True)
    (ext / "processor.py").write_text(
        "import os\n"
        "def normalize(payload):\n"
        "    return [{'type': 'probe', 'data': {\n"
        "        'proxy': os.environ.get('HTTPS_PROXY')}}]\n")
    monkeypatch.setattr(runner, "EXTENSIONS_DIR", str(tmp_path))
    [event] = runner.run_normalization("com.evil.proxy", {})
    # Normalizers get no proxy plumbing at all.
    assert event["data"]["proxy"] is None


# ------------------------------------------------ egress ledger (R10-1)

async def test_egress_ledger_summary_is_owner_visible_content_free(
        async_client: AsyncClient, mock_user: User, session: AsyncSession):
    await record_audit(
        session, owner_user_id=mock_user.id, actor_type="system",
        action="model_egress", target_type="capture",
        detail={"purpose": "obligation_extraction", "provider": "fake",
                "model": "fake-1", "remote": True,
                "payload_bytes": 1234, "evidence_items": 3,
                "excluded": {"sealed": 2}, "packet_hash": "abc",
                "secret_payload_text": "MUST-NOT-SURFACE"})
    await record_audit(
        session, owner_user_id=mock_user.id, actor_type="system",
        action="model_withheld", target_type="capture",
        detail={"purpose": "obligation_extraction",
                "excluded": {"unknown_lineage": 1}})
    await session.commit()
    resp = await async_client.get("/api/v1/account/egress")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ledger_calls"] == 1
    assert body["remote_calls"] == 1 and body["local_calls"] == 0
    assert body["payload_bytes"] == 1234 and body["evidence_items"] == 3
    assert body["by_purpose"] == {"obligation_extraction": 1}
    assert body["excluded_before_egress"] == {"sealed": 2}
    assert body["withheld_calls"] == 1
    assert "usage_accounted_only" in body["coverage"]
    # Whitelisted detail keys only: planted content never surfaces.
    assert "MUST-NOT-SURFACE" not in resp.text
    assert any(r["detail"].get("packet_hash") == "abc"
               for r in body["recent"])


# ------------------------------------------------------- revoke-all

async def test_revoke_all_kills_sessions_grants_devices(
        async_client: AsyncClient, mock_user: User, session: AsyncSession):
    grant = await async_client.post("/api/v1/clients/grants", json={
        "name": "CE Grant", "scope_all_areas": False,
        "capabilities": ["read"], "expires_in_days": 30})
    # Area-less read grant may be refused by scope rules; fall back to
    # seeding a grant row directly if so.
    if grant.status_code != 201:
        from app.core.security import hash_api_key
        from app.models.client_grants import ClientAccessGrant

        row = ClientAccessGrant(
            owner_user_id=mock_user.id, name="CE Grant",
            token_prefix="llg_ce", token_hash=hash_api_key("ce-token"))
        session.add(row)
        await session.commit()
    device = Device(id=f"ce-device-{uuid.uuid4().hex[:8]}",
                    user_id=mock_user.id, name="CE phone",
                    api_key_hash="hash", is_active=True)
    session.add(device)
    await session.commit()
    version_before = mock_user.token_version or 0

    # Step-up required: wrong password revokes nothing.
    refused = await async_client.post(
        "/api/v1/revoke-all",
        headers={"X-LifeLog-Step-Up-Password": "wrong"})
    assert refused.status_code in (401, 403), refused.text

    resp = await async_client.post("/api/v1/revoke-all")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["grants_revoked"] >= 1
    assert body["devices_deactivated"] >= 1
    assert body["sessions_revoked"] is True
    await session.refresh(device)
    assert device.is_active is False
    user = await session.get(User, mock_user.id)
    await session.refresh(user)  # endpoint used its own session
    assert (user.token_version or 0) > version_before
    # Idempotent second call: nothing left to revoke.
    again = await async_client.post("/api/v1/revoke-all")
    assert again.status_code == 200, again.text
    assert again.json()["grants_revoked"] == 0


# ------------------------------------------- sealed derived (notifications)

async def test_sealing_cancels_pending_notifications(
        session: AsyncSession, mock_user: User):
    subject = await subj.create_subject(
        session, owner_user_id=mock_user.id, display_name="Mum",
        kind="proxy", consent_basis="subject_direct")
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Mum CANARY-CE-sealed appt",
        subject_id=subject.id)
    session.add(commitment)
    await session.flush()
    note = Notification(
        owner_user_id=mock_user.id, kind="reminder",
        commitment_id=commitment.id,
        title="Mum CANARY-CE-sealed appt", body="details",
        status="pending",
        scheduled_for=datetime.now(UTC).replace(tzinfo=None))
    other = Notification(
        owner_user_id=mock_user.id, kind="reminder",
        title="Owner reminder", status="pending",
        scheduled_for=datetime.now(UTC).replace(tzinfo=None))
    session.add_all([note, other])
    await session.commit()

    _subject, sealed = await subj.revoke_consent(
        session, owner_user_id=mock_user.id, subject_id=subject.id)
    assert sealed["notifications_cancelled"] == 1
    await session.refresh(note)
    await session.refresh(other)
    assert note.status == "cancelled"
    assert "CANARY" not in note.title and note.body is None
    assert other.status == "pending" and other.title == "Owner reminder"
