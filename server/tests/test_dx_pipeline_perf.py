"""DX deterministic-pipeline perf: behaviour-preserving optimizations.

Each test pins equivalence with the pre-DX behaviour:
- depend() is one INSERT ... ON CONFLICT DO NOTHING (was SELECT +
  INSERT + flush); duplicate edges, self-edges, and owner=None behave
  exactly as before, and the edge is visible in-transaction.
- check_caps() computes its spend slices in two conditional-sum
  queries (was up to five _spent() calls); slices must equal _spent()
  for every cap dimension, including legacy NULL-surface usage rows
  counting as background and reservations counting only when
  explicitly background.
- ai.py imports litellm/tiktoken/openai lazily; count_tokens results
  are unchanged and the encoder is cached.
- Interpretation schema JSON is cached and identical to a fresh
  model_json_schema() dump.
"""

import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.accounting import AIBudgetReservation, AIUsage
from app.models.intelligence import MemoryDependency
from app.services import ai
from app.services.cost_controls import (
    Purpose,
    Surface,
    _spent,
    _spent_slices,
)
from app.services.memory_dependencies import depend


@pytest.mark.asyncio
@pytest.mark.integration
async def test_depend_idempotent_visible_and_guarded(session, mock_user):
    owner = mock_user.id
    src, dst = uuid.uuid4(), uuid.uuid4()
    await depend(session, owner, "event", src, "evidence_span", dst)
    # Duplicate edge: no error, still one row.
    await depend(session, owner, "event", src, "evidence_span", dst)
    # Self-edge and owner=None are no-ops, as before.
    await depend(session, owner, "event", src, "event", src)
    await depend(session, None, "event", src, "evidence_span", uuid.uuid4())
    rows = (await session.execute(
        select(MemoryDependency).where(
            MemoryDependency.owner_user_id == owner))).scalars().all()
    assert len(rows) == 1
    assert (rows[0].source_type, rows[0].source_id,
            rows[0].target_type, rows[0].target_id) == (
                "event", src, "evidence_span", dst)
    # Visible to a later query in the same transaction (the old flush
    # guaranteed this; the upsert INSERT must too).
    found = await session.scalar(select(MemoryDependency.id).where(
        MemoryDependency.owner_user_id == owner,
        MemoryDependency.source_id == src,
        MemoryDependency.target_id == dst))
    assert found == rows[0].id
    await session.commit()
    # Re-depending after commit is still a no-op.
    await depend(session, owner, "event", src, "evidence_span", dst)
    await session.commit()
    rows = (await session.execute(
        select(MemoryDependency).where(
            MemoryDependency.owner_user_id == owner))).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_spent_slices_equal_spent(session, mock_user):
    owner = mock_user.id
    now = datetime.now(UTC).replace(tzinfo=None)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    yesterday = day_start - timedelta(hours=1)
    if yesterday < month_start:  # first of month: keep inside month
        yesterday = month_start
    session.add_all([
        # Today, interpret, background: effective = max(cost, shadow).
        AIUsage(owner_user_id=owner, provider="t", model="t",
                purpose="interpret", surface="background",
                cost=0.01, shadow_cost=0.03, created_at=now),
        # Today, extract, legacy NULL surface (counts as background).
        AIUsage(owner_user_id=owner, provider="t", model="t",
                purpose="extract", surface=None,
                cost=0.02, shadow_cost=0.0, created_at=now),
        # Today, recall, interactive (not background).
        AIUsage(owner_user_id=owner, provider="t", model="t",
                purpose="recall", surface="interactive",
                cost=0.04, shadow_cost=0.0, created_at=now),
        # Earlier this month, interpret, background.
        AIUsage(owner_user_id=owner, provider="t", model="t",
                purpose="interpret", surface="background",
                cost=0.05, shadow_cost=0.0, created_at=yesterday),
        # Live reservations: background interpret today; interactive
        # recall today (must not count as background); expired one.
        AIBudgetReservation(
            owner_user_id=owner, purpose="interpret",
            surface="background", estimated_micro_usd=10_000,
            status="reserved", created_at=now,
            expires_at=now + timedelta(hours=1)),
        AIBudgetReservation(
            owner_user_id=owner, purpose="recall",
            surface="interactive", estimated_micro_usd=20_000,
            status="reserved", created_at=now,
            expires_at=now + timedelta(hours=1)),
        AIBudgetReservation(
            owner_user_id=owner, purpose="interpret",
            surface="background", estimated_micro_usd=99_000,
            status="reserved", created_at=now,
            expires_at=now - timedelta(hours=1)),
    ])
    await session.commit()

    slices = await _spent_slices(
        session, owner, day_start=day_start, month_start=month_start,
        purpose=Purpose.INTERPRET)
    expected = {
        "day": await _spent(session, owner, day_start),
        "day_purpose": await _spent(
            session, owner, day_start, purpose=Purpose.INTERPRET),
        "day_background": await _spent(
            session, owner, day_start, surface=Surface.BACKGROUND),
        "month": await _spent(session, owner, month_start),
        "month_background": await _spent(
            session, owner, month_start, surface=Surface.BACKGROUND),
    }
    for key, value in expected.items():
        assert slices[key] == pytest.approx(value), key


@pytest.mark.unit
def test_count_tokens_unchanged_and_cached():
    assert ai.count_tokens("hello world this is a test") == 6
    assert ai.count_tokens("") == 0
    # Second call reuses the cached encoding, same result.
    assert ai.count_tokens("hello world this is a test") == 6
    assert "gpt-4" in ai._TOKEN_ENCODINGS


@pytest.mark.unit
def test_ai_import_does_not_load_litellm():
    code = (
        "import sys; sys.path.insert(0, '.');"
        "from app.services import ai;"
        "assert 'litellm' not in sys.modules, 'litellm loaded at import';"
        "assert ai.count_tokens('hello world') == 2;"
        "assert 'litellm' not in sys.modules, 'litellm loaded by count_tokens';"
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        timeout=120)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


@pytest.mark.unit
def test_interpretation_schema_json_cached_and_identical():
    import json

    from app.services.incremental import (
        Interpretation,
        _interpretation_schema_json,
    )

    first = _interpretation_schema_json()
    assert first == json.dumps(Interpretation.model_json_schema())
    assert _interpretation_schema_json() is first
