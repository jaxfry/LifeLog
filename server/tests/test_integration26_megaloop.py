"""INTEGRATION-26 cross-walls: DN (test-suite) x DU (Fireworks helper).

DN was based on integration-23, DU on integration-25; the seams:

1. DN conftest (xdist/pragmas/bcrypt) x DU helper: a manager-shell
   FIREWORKS_HELPER_PATH must never turn tests into live egress --
   conftest strips it before app import, so the default client is
   the abstaining stub, not the helper transport.
2. DN egress busy_timeout fail-fast x connection pool: the side
   session sets busy_timeout=100 on a pooled connection; that must
   not leak back into the pool, or every later writer on that
   connection (DU helper lanes ledger before every call) inherits
   a 100ms lock budget instead of conftest's 10000ms and flakes
   locked under xdist contention.
3. DN fail-fast ported to the shared _write_ledger_row helper
   (DN predated that refactor): egress AND withheld rows fall
   back to the caller's transaction fast when the caller holds
   the SQLite write lock, never stalling the model call.
4. DU caps pre-egress under DN conftest: cap refusal = helper
   never invoked, no egress row, budget_cap queue row present.

Synthetic only; mock helper, no network.
"""

import os
import time
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlmodel import select

from app.core.config import settings
from app.models.captures import Capture
from app.models.ownership import AgentAuditEvent
from app.services.egress_ledger import (
    record_model_egress,
    record_model_withheld,
)
from app.services.fireworks_client import (
    PINNED_MODEL,
    FireworksHelperModelClient,
    fireworks_configured,
)
from app.services.model_lanes import set_ratification
from app.services.model_wiring import run_capture_extraction
from app.services.nightly_adjudication import (
    StubModelClient,
    default_model_client,
)


def test_conftest_strips_helper_no_live_egress_in_tests(monkeypatch):
    # Even when the manager shell exports a helper path (the smoke
    # command does), conftest popped it before app import.
    assert "FIREWORKS_HELPER_PATH" not in os.environ
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    if not getattr(settings, "FIREWORKS_HELPER_PATH", None):
        assert not fireworks_configured()
        client = default_model_client()
        assert isinstance(client, StubModelClient)
        assert not isinstance(client, FireworksHelperModelClient)


@pytest.mark.asyncio
async def test_egress_busy_timeout_not_leaked_to_pool(session, mock_user):
    await session.commit()
    assert await record_model_egress(
        session, mock_user.id, purpose="capture_extraction",
        provider="fireworks", model=PINNED_MODEL, remote=True,
        payload=b"synthetic")
    # Hold several pooled connections at once; none may carry the
    # side session's 100ms fail-fast budget back into the pool.
    factory = async_sessionmaker(
        session.bind, class_=AsyncSession, expire_on_commit=False)
    held = [factory() for _ in range(5)]
    try:
        timeouts = []
        for s in held:
            timeouts.append((await s.execute(
                text("PRAGMA busy_timeout"))).scalar())
        assert timeouts == [10000] * 5, timeouts
    finally:
        for s in held:
            await s.close()


@pytest.mark.asyncio
async def test_ledger_rows_fail_fast_under_held_write_lock(
        session, mock_user):
    # Caller holds an uncommitted write transaction (budget
    # reservation shape): side-session commit can never win.
    session.add(Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 4, 12, 0),
        timezone="America/Vancouver", subject_kind="self",
        text_content="synthetic held lock"))
    await session.flush()
    start = time.monotonic()
    assert await record_model_egress(
        session, mock_user.id, purpose="capture_extraction",
        provider="fireworks", model=PINNED_MODEL, remote=True,
        payload=b"synthetic")
    assert await record_model_withheld(
        session, mock_user.id, purpose="capture_extraction",
        provider="fireworks", model=PINNED_MODEL, remote=True,
        sensitive_categories=["health"])
    elapsed = time.monotonic() - start
    # DN fail-fast (100ms), not conftest's 10000ms wait, twice over.
    assert elapsed < 2.0, elapsed
    await session.commit()
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    actions = [a.action for a in audits]
    assert actions.count("model_egress") == 1
    assert actions.count("model_withheld") == 1


@pytest.mark.asyncio
async def test_du_caps_refuse_before_helper_egress(
        session, mock_user, monkeypatch, tmp_path):
    argv_file = tmp_path / "argv.json"
    script = tmp_path / "chat.py"
    script.write_text(
        "import json, sys\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        "print(json.dumps({'served_model': 'deepseek-v4p1-flash-1214',"
        " 'content': '{\"obligations\": []}', 'usage': {}}))\n")
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    monkeypatch.setattr(settings, "FIREWORKS_MODEL", PINNED_MODEL)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", 0.001)
    await set_ratification(session, mock_user.id, ratified=True)
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 4, 12, 0),
        timezone="America/Vancouver", subject_kind="self",
        text_content="Essay draft due Jan 13")
    session.add(capture)
    await session.commit()
    result = await run_capture_extraction(
        session, capture, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "budget_capped", result
    assert not argv_file.exists()  # caps bind before any egress
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    assert [a for a in audits if a.action == "model_egress"] == []
    assert any(a.action == "model_queue" and "budget_cap" in str(
        (a.detail or {}).get("reason")) for a in audits)
