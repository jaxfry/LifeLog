"""Megaloop INTEGRATION 5: impl-x lineage perf on top of T x U x V x W.

Synthetic only. Pins the decisions this merge had to make: X's lineage
migration renumbers 055->056 behind U's ask-ledger snapshot (single head),
the bulk lineage verdicts X wired into known-context still exclude
private-lineage declarations, and the derived lineage epoch cache never
rides the exit archive.
"""

import uuid
from datetime import UTC, datetime

import pytest

from app.models.assistant_context import UserContext
from app.models.captures import Capture
from app.models.context import LineageEpoch
from app.services.account_export import build_account_export_zip
from app.services.assistant_context import current_user_context
from app.services.context import lineage_permits_many, set_policy
from app.services.memory_dependencies import depend

NOW = datetime.now(UTC).replace(tzinfo=None)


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
