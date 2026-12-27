"""Megaloop INTEGRATION 9 walls: impl-al x prior lanes.

AL branched from the integration-8 tip, so the merge is clean; these
pin the seams integration had to decide: the export passphrase is not
a step-up substitute (AI-era gate unchanged), subject-partition
encrypted export round-trips through the same container, and plain
ZIP stays the default export (anti-lock-in; encrypted is the option).
Synthetic data only.
"""

import pytest
from httpx import AsyncClient

from app.models.auth import User
from app.services.encrypted_export import (
    decrypt_export_bytes,
    is_encrypted_export,
)

PASS = "correct horse battery staple"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_encrypted_export_passphrase_is_not_step_up(
    async_client: AsyncClient, mock_user: User,
) -> None:
    # A correct export passphrase with a wrong step-up password is
    # still refused: encryption wraps the archive, it does not
    # authenticate the owner.
    refused = await async_client.get(
        "/api/v1/account/export?encrypted=true",
        headers={"X-LifeLog-Export-Passphrase": PASS,
                 "X-LifeLog-Step-Up-Password": "wrong"})
    assert refused.status_code in (401, 403), refused.text

    # CE: encrypted is the default; plain ZIP is explicit opt-in only.
    plain = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert plain.status_code == 200, plain.text
    assert plain.headers["content-type"] == "application/zip"
    assert not is_encrypted_export(plain.content)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_subject_encrypted_export_round_trip(
    async_client: AsyncClient, mock_user: User,
) -> None:
    created = await async_client.post("/api/v1/subjects", json={
        "display_name": "Mum", "kind": "proxy",
        "consent_basis": "subject_direct"})
    assert created.status_code == 201, created.text
    subject_id = created.json()["id"]

    missing = await async_client.get(
        f"/api/v1/subjects/{subject_id}/export?encrypted=true")
    assert missing.status_code == 400, missing.text

    exported = await async_client.get(
        f"/api/v1/subjects/{subject_id}/export?encrypted=true",
        headers={"X-LifeLog-Export-Passphrase": PASS})
    assert exported.status_code == 200, exported.text
    assert exported.headers["x-lifelog-export-encryption"] == "scrypt-aes-256-gcm"
    assert is_encrypted_export(exported.content)
    assert decrypt_export_bytes(exported.content, PASS)[:2] == b"PK"
