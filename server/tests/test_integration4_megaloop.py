"""Megaloop INTEGRATION 4: T x U x V x W cross-lane walls.

Synthetic only. Pins the semantics the T/U/V/W merges had to decide:
U's snapshot migration renumbers behind O's 054 with a single head,
O's batch_id + map surface and U's calibration snapshot coexist on one
ledger row and survive export/restore, and W's poller credentials stay
out of the exit archive (Q deduped, not re-merged).
"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.config import Extension
from app.models.sources import SourceConnection
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.amendments import record_existing_ask
from app.services.source_secrets import set_source_secret

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def test_migration_chain_single_head_behind_o_054():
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
    # O owns 054 (map surface); U's snapshot is 055 revising it.
    assert revisions["054"][0] == "054_ask_ledger_map_surface.py"
    assert revisions["055"] == ("055_ask_ledger_snapshot.py", "054")
    # Integration-5 (impl-x lineage perf) renumbered 055->056 behind U.
    assert revisions["056"] == ("056_lineage_perf.py", "055")
    # Integration-6 (impl-y subject partitions) renumbered 056->057 behind X.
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
async def test_ledger_batch_map_and_snapshot_union_round_trips(
        session, mock_user):
    # O: batch_id + surface="map". U: decision-time snapshot. One row,
    # all three, preserved through I's export/restore.
    now = datetime.now(UTC).replace(tzinfo=None)
    batch_id = uuid.uuid4()
    snapshot = {"existence_confidence": 0.91, "band": "likely",
                "detector": "integration4"}
    entry = await record_existing_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="map", surfaced_at=now - timedelta(days=1),
        value_score=0.9, batch_id=batch_id, snapshot=snapshot)
    await session.commit()
    assert entry.batch_id == batch_id
    assert entry.surface == "map"
    assert entry.snapshot == snapshot

    archive = await build_account_export_zip(session, mock_user)
    restored_user = User(username=f"u{uuid.uuid4().hex[:8]}",
                         hashed_password="x")
    session.add(restored_user)
    await session.commit()
    summary = await import_account_export(session, restored_user, archive)
    await session.commit()

    assert summary["ask_ledger_entries"] == 1
    entries = list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == restored_user.id))).scalars())
    assert len(entries) == 1
    assert entries[0].surface == "map"
    assert entries[0].batch_id == batch_id
    assert entries[0].snapshot == snapshot


@pytest.mark.asyncio
async def test_w_poller_credentials_never_in_exit_archive(session, mock_user):
    # W's real pollers ride Q's OAuth broker (already merged, deduped);
    # their tokens are SourceSecrets and must not ride the exit archive.
    for extension_id in ("com.lifelog.gmail", "com.lifelog.calendar",
                         "com.lifelog.spotify"):
        if await session.get(Extension, extension_id) is None:
            session.add(Extension(id=extension_id, version="0.1.0", config={
                "id": extension_id, "version": "0.1.0",
                "capabilities": ["collector", "normalizer"]}))
        connection = SourceConnection(
            user_id=mock_user.id, extension_id=extension_id,
            name=extension_id, config={})
        session.add(connection)
        await session.flush()
        canary = f"poller-canary-{uuid.uuid4().hex}"
        await set_source_secret(session, connection.id, "access_token", canary)
        await set_source_secret(session, connection.id, "refresh_token", canary)
    await session.commit()

    archive = await build_account_export_zip(session, mock_user)
    assert b"poller-canary-" not in archive
    assert b"access_token" not in archive
    assert b"refresh_token" not in archive
