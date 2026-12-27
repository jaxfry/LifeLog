"""Megaloop INTEGRATION 5: impl-x lineage perf on top of T x U x V x W.

Synthetic only. Pins the decisions this merge had to make: X's lineage
migration renumbers 055->056 behind U's ask-ledger snapshot (single head),
the bulk lineage verdicts X wired into known-context still exclude
private-lineage declarations, and the derived lineage epoch cache never
rides the exit archive.
"""

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.models.assistant_context import UserContext
from app.models.captures import Capture
from app.models.context import LineageEpoch
from app.services.account_export import build_account_export_zip
from app.services.assistant_context import current_user_context
from app.services.context import lineage_permits_many, set_policy
from app.services.memory_dependencies import depend

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NOW = datetime.now(UTC).replace(tzinfo=None)


def test_migration_chain_single_head_057_behind_u_055():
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
    # O owns 054 (map surface), U owns 055 (snapshot); X renumbered to 056.
    assert revisions["054"][0] == "054_ask_ledger_map_surface.py"
    assert revisions["055"] == ("055_ask_ledger_snapshot.py", "054")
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
async def test_bulk_lineage_excludes_private_declaration(session, mock_user):
    # X rewired current_user_context to one bulk verdict; a private policy
    # on the source capture must still exclude its declaration, and a
    # descendant reading of that capture must not permit either.
    plain = Capture(user_id=mock_user.id, kind="note", captured_at=NOW,
                    privacy={}, status="ready")
    secret = Capture(user_id=mock_user.id, kind="note", captured_at=NOW,
                     privacy={}, status="ready")
    session.add_all([plain, secret])
    await session.flush()
    session.add_all([
        UserContext(owner_user_id=mock_user.id, kind="goal", key="plain_goal",
                    content="plain", source_capture_id=plain.id),
        UserContext(owner_user_id=mock_user.id, kind="goal", key="secret_goal",
                    content="secret", source_capture_id=secret.id),
    ])
    reading_id = uuid.uuid4()
    await depend(session, mock_user.id, "capture", secret.id,
                 "memory_reading", reading_id)
    await set_policy(session, mock_user.id, "capture", secret.id,
                     visibility="private")
    await session.commit()

    records = await current_user_context(
        session, mock_user.id, enforce_policy=True)
    assert [record.key for record in records] == ["plain_goal"]

    verdicts = await lineage_permits_many(
        session, mock_user.id,
        [("capture", plain.id), ("capture", secret.id),
         ("memory_reading", reading_id)],
        areas=[None])
    assert verdicts[("capture", plain.id)] is True
    assert verdicts[("capture", secret.id)] is False
    assert verdicts[("memory_reading", reading_id)] is False


@pytest.mark.asyncio
async def test_lineage_epoch_cache_never_in_exit_archive(session, mock_user):
    # lineage_epochs is a derived restriction-cache epoch (migration 056),
    # not user data: it must not ride the exit archive.
    session.add(LineageEpoch(owner_user_id=mock_user.id, epoch=7))
    await session.commit()
    archive = await build_account_export_zip(session, mock_user)
    assert b"lineage_epoch" not in archive
