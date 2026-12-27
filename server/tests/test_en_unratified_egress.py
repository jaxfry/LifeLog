"""EN cold unratified egress ledger truth.

c29 cold_ignorer: lanes_enabled=0 yet unratified_model_calls 65/63,
all ``model_egress`` rows (incremental_interpretation 62/60 +
interactive_assistant 3/3), Fireworks calls/cost 0. Diagnosis: the
sim stand-in reader/assistant (provider ``test``, remote=False)
ledgers the same ``model_egress`` action as a remote call, and the
scorer counted every row. Nothing left the machine; the ledger and
scorer could not say so. These tests pin the kind split
(remote/local/standin/unknown) and that an unratified owner's lanes
abstain with zero egress rows. Consent is not weakened: unknown
fails closed beside remote, never as local.
"""

import pytest
from sqlmodel import select

from app.models.ownership import AgentAuditEvent
from app.services.audit import record_audit
from app.services.egress_ledger import (
    egress_kind_for,
    egress_kind_of,
    egress_summary,
    record_model_egress,
    safe_egress_detail,
)


@pytest.mark.unit
@pytest.mark.parametrize(("provider", "remote", "kind"), [
    ("fireworks", True, "remote"),
    ("openrouter", True, "remote"),
    # remote flag wins over a stand-in name: overstate, never hide
    ("test", True, "remote"),
    ("test", False, "standin"),
    ("fake", False, "standin"),
    ("stub", False, "standin"),
    ("local", False, "local"),
    ("ollama", False, "local"),
    # legacy rows with no remote flag fail closed as unknown
    ("fireworks", None, "unknown"),
    (None, None, "unknown"),
])
def test_egress_kind_classification(provider, remote, kind):
    assert egress_kind_for(provider, remote) == kind
    assert egress_kind_of(
        {"provider": provider, "remote": remote}) == kind


@pytest.mark.unit
def test_stamped_kind_cannot_understate():
    # A crafted/restored row stamping itself local over a remote or
    # unknown provider is re-derived, never trusted (EG import).
    assert egress_kind_of({"provider": "fireworks", "remote": True,
                           "egress_kind": "local"}) == "remote"
    assert egress_kind_of({"provider": "fireworks",
                           "egress_kind": "standin"}) == "unknown"
    assert safe_egress_detail(
        {"provider": "test", "remote": False,
         "purpose": "incremental_interpretation"}
    )["egress_kind"] == "standin"


@pytest.mark.integration
async def test_summary_splits_standin_local_remote_unknown(
        session, mock_user):
    # c29 shape: stand-in incremental + interactive rows.
    for purpose in ("incremental_interpretation",
                    "incremental_interpretation",
                    "interactive_assistant"):
        await record_model_egress(
            session, mock_user.id, purpose=purpose, provider="test",
            model="standin-typical-reader", remote=False,
            payload=b"synthetic")
    await record_model_egress(
        session, mock_user.id, purpose="nightly_inference",
        provider="fireworks", model="pinned", remote=True,
        payload=b"synthetic")
    await record_model_egress(
        session, mock_user.id, purpose="legacy_embedding",
        provider="local", model="local-embed", remote=False,
        payload=b"synthetic")
    # Legacy purpose-only row (ask pipeline shape): unknown kind.
    await record_audit(
        session, owner_user_id=mock_user.id, actor_type="system",
        action="model_egress", target_type="ask_pipeline",
        detail={"purpose": "ask_pipeline", "candidates": 2})
    await session.commit()

    rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == mock_user.id,
            AgentAuditEvent.action == "model_egress"))).scalars())
    kinds = sorted((r.detail or {}).get("egress_kind") for r in rows)
    assert kinds == ["local", "remote", "standin", "standin",
                     "standin", "unknown"]

    summary = await egress_summary(session, mock_user.id)
    assert summary["ledger_calls"] == 6
    assert summary["remote_calls"] == 1
    assert summary["standin_calls"] == 3
    assert summary["unknown_calls"] == 1
    assert summary["by_kind"] == {
        "standin": 3, "remote": 1, "local": 1, "unknown": 1}
    assert summary["standin_by_purpose"] == {
        "incremental_interpretation": 2, "interactive_assistant": 1}
    assert summary["remote_by_purpose"] == {"nightly_inference": 1}
    assert summary["unknown_by_purpose"] == {"ask_pipeline": 1}
    assert summary["local_by_purpose"] == {"legacy_embedding": 1}
    # by_purpose total unchanged for existing consumers.
    assert summary["by_purpose"]["incremental_interpretation"] == 2


@pytest.mark.integration
async def test_unratified_owner_lanes_abstain_zero_egress(
        session, mock_user):
    """No ratification -> every lane disabled, ask lane abstains,
    and no model_egress row of any kind is written."""
    from app.services.ask_generation import run_ask_generation_for_owner
    from app.services.model_lanes import resolve_lanes

    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["ratified"] is False
    assert not any(lane["enabled"]
                   for lane in resolved["lanes"].values())

    result = await run_ask_generation_for_owner(session, mock_user.id)
    assert result["status"] == "disabled"

    rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == mock_user.id,
            AgentAuditEvent.action == "model_egress"))).scalars())
    assert rows == []
    summary = await egress_summary(session, mock_user.id)
    assert summary["remote_calls"] == 0
    assert summary["by_kind"] == {}
