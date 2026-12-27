"""FD: claims-cap truncation must name the loss, in archive + restore."""

import io
import json
import zipfile
from datetime import datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.claims import MemoryClaim
from app.services import account_export
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export


@pytest.mark.asyncio
async def test_claims_truncation_names_dropped_count(
    session: AsyncSession, mock_user: User, monkeypatch,
):
    monkeypatch.setattr(account_export, "_CLAIMS_LIMIT", 3)
    base = datetime(2020, 1, 1)
    session.add_all([
        MemoryClaim(owner_user_id=mock_user.id, kind="attribute",
                    predicate=f"p{i}", value={"i": i}, extractor="fd",
                    extraction_version="1", ontology_version="1",
                    derivation_key=f"fd:{i}",
                    learned_at=base + timedelta(days=i))
        for i in range(5)])
    await session.commit()
    archive = await build_account_export_zip(session, mock_user)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        memories = json.loads(zf.read("memories.json"))
    assert memories["truncated"] is True
    assert memories["claims_total"] == 5
    assert memories["claims_dropped"] == 2
    assert manifest["truncated"] == {
        "claims": True, "claims_total": 5, "claims_dropped": 2}
    assert [c["predicate"] for c in memories["claims"]] == ["p4", "p3", "p2"]

    restored = User(username="fd-restored", hashed_password="x", is_active=True)
    session.add(restored)
    await session.commit()
    summary = await import_account_export(session, restored, archive)
    assert summary["memories"] == 3
    assert summary["claims_truncated"] is True
    assert summary["claims_dropped"] == 2
