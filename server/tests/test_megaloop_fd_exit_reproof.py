"""FD claims-cap loss, GB resolution: export pages through ALL
eligible claims (page size monkeypatched small); nothing dropped,
truncated/dropped fields report False/0, restore gets every claim."""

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
async def test_claims_pagination_exports_every_claim(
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
        for i in range(7)])
    await session.commit()
    archive = await build_account_export_zip(session, mock_user)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        memories = json.loads(zf.read("memories.json"))
    assert memories["truncated"] is False
    assert memories["claims_total"] == 7
    assert memories["claims_dropped"] == 0
    assert manifest["truncated"] == {
        "claims": False, "claims_total": 7, "claims_dropped": 0}
    assert [c["predicate"] for c in memories["claims"]] == [
        "p6", "p5", "p4", "p3", "p2", "p1", "p0"]

    restored = User(username="fd-restored", hashed_password="x", is_active=True)
    session.add(restored)
    await session.commit()
    summary = await import_account_export(session, restored, archive)
    assert summary["memories"] == 7
    assert summary["claims_truncated"] is False
    assert summary["claims_dropped"] == 0
