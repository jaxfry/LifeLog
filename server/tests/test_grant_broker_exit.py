"""Megaloop F: grant broker (areas x streams x window x purpose x mode x
expiry), ratification not model-callable, background read-only tier,
dry-run inference rules, and the export->restore->continue exit drill."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment
from app.services import inference_rules as rules
from app.services.client_grants import (
    authenticate_grant,
    authorize_grant_request,
    issue_grant,
    revoke_grant,
)
from app.services.exit_drill import run_exit_drill
from app.services.mcp_server import handle_mcp_rpc, mcp_resources_for_grant, mcp_tools_for_grant


async def _owner(session: AsyncSession, name: str = "broker-owner") -> User:
    user = User(username=name, hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _call(session, grant, name, arguments=None):
    body, code = await handle_mcp_rpc(session, grant, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert code == 200 and body is not None
    if body.get("error"):
        return {"error": body["error"]["message"]}, True
    result = body["result"]
    return result["structuredContent"], result["isError"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stream_purpose_mode_and_background_tier_enforced_per_request(
    session: AsyncSession,
) -> None:
    owner = await _owner(session)
    session.add(Commitment(owner_user_id=owner.id, title="Pay rent",
                           status="planned", data={}))
    await session.commit()

    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="narrow",
        scope_all_areas=True, capabilities=["read"],
        stream_types=["commitments"], purpose="rent-check", mode="read",
    )
    # Stream scope: commitments in, search (evidence) out -- in list and call.
    assert [t["name"] for t in mcp_tools_for_grant(grant)] == ["lifelog_commitments"]
    data, err = await _call(session, grant, "lifelog_search",
                            {"query": "rent", "purpose": "rent-check"})
    assert err and "stream" in data["error"].casefold()
    # Purpose binding: missing/wrong purpose denied, exact purpose works.
    data, err = await _call(session, grant, "lifelog_commitments", {})
    assert err and "purpose" in data["error"].casefold()
    data, err = await _call(session, grant, "lifelog_commitments",
                            {"purpose": "something-else"})
    assert err
    data, err = await _call(session, grant, "lifelog_commitments",
                            {"purpose": "rent-check"})
    assert not err and data["deadlines"][0]["title"] == "Pay rent"
    # Mode ceiling: read-mode grant cannot capture even if capability forged.
    grant.capabilities = ["read", "capture"]
    assert authorize_grant_request(grant, capability="capture",
                                   purpose="rent-check") is not None
    grant.capabilities = ["read"]

    # Background tier: read-only at issue time and per request.
    with pytest.raises(ValueError, match="read-only"):
        await issue_grant(
            session, owner_user_id=owner.id, name="bg-write",
            scope_all_areas=True, capabilities=["read", "capture"],
            tier="background",
        )
    bg, _ = await issue_grant(
        session, owner_user_id=owner.id, name="bg",
        scope_all_areas=True, capabilities=["read"], tier="background",
    )
    assert bg.mode == "read"
    assert all(t["annotations"]["readOnlyHint"] for t in mcp_tools_for_grant(bg))
    data, err = await _call(session, bg, "lifelog_remember", {"text": "sneaky"})
    assert err
    data, err = await _call(session, bg, "lifelog_propose_action", {
        "summary": "x", "action_type": "create_commitment", "action": {}})
    assert err
    assert mcp_resources_for_grant(bg)  # reads still allowed


@pytest.mark.asyncio
@pytest.mark.integration
async def test_window_clamps_and_disclosure_budget_caps(session: AsyncSession) -> None:
    owner = await _owner(session, "window-owner")
    now = datetime.now(UTC).replace(tzinfo=None)
    old = Capture(user_id=owner.id, kind="note", status="ready",
                  captured_at=now - timedelta(days=90), text_content="old secret")
    session.add(old)
    await session.commit()
    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="windowed",
        scope_all_areas=True, capabilities=["read"],
        window_start=now - timedelta(days=7), window_end=now + timedelta(days=1),
        max_response_chars=400,
    )
    # Wholly-outside timeline request denied, not widened.
    data, err = await _call(session, grant, "lifelog_timeline", {
        "start_at": (now - timedelta(days=60)).isoformat(),
        "end_at": (now - timedelta(days=30)).isoformat(),
    })
    assert err and "window" in data["error"].casefold()
    # Inspecting evidence older than the window is refused.
    data, err = await _call(session, grant, "lifelog_inspect_evidence",
                            {"source_id": str(old.id)})
    assert err
    # Disclosure budget: oversized response refused with the cap named.
    session.add_all([
        Commitment(owner_user_id=owner.id, title=f"Task {i} " + "x" * 80,
                   status="planned", due_at=now + timedelta(hours=1), data={})
        for i in range(20)
    ])
    await session.commit()
    data, err = await _call(session, grant, "lifelog_commitments", {"limit": 20})
    assert err and data.get("disclosure_budget_chars") == 400


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ratification_forget_export_revoke_not_model_callable(
    session: AsyncSession,
) -> None:
    owner = await _owner(session, "ratify-owner")
    grant, token = await issue_grant(
        session, owner_user_id=owner.id, name="full",
        scope_all_areas=True, capabilities=["read", "capture", "propose"],
        mode="act",
    )
    names = [t["name"] for t in mcp_tools_for_grant(grant)]
    assert not any(v in n for n in names
                   for v in ("ratify", "forget", "export", "revoke", "approve"))
    for verb in ("lifelog_ratify", "lifelog_forget", "lifelog_export",
                 "lifelog_revoke_grant", "lifelog_ratify_rule"):
        data, err = await _call(session, grant, verb, {})
        assert err and "owner-only" in data["error"], verb
    # Propose only stages pending; nothing executes without the owner.
    data, err = await _call(session, grant, "lifelog_propose_action", {
        "summary": "Create task", "action_type": "create_commitment",
        "action": {"title": "Staged only"},
    })
    assert not err
    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner.id))).scalars())
    assert items and all(i.status == "pending" for i in items)
    assert await session.scalar(select(Commitment).where(
        Commitment.title == "Staged only")) is None
    # Revocation bites per-request, mid-session, and at auth.
    await revoke_grant(session, owner.id, grant.id)
    assert await authenticate_grant(session, token) is None
    data, err = await _call(session, grant, "lifelog_commitments", {})
    assert err and "revoked" in data["error"].casefold()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inference_rule_disabled_dry_run_ratify_enable(
    session: AsyncSession,
) -> None:
    owner = await _owner(session, "rule-owner")
    other = await _owner(session, "rule-other")
    rule = await rules.propose_rule(
        session, owner_user_id=owner.id, name="borrowed -> return task",
        evidence="Owner approved 4 return reminders for borrowed items.",
        condition={"stream": "captures", "contains": "borrowed"},
        effect={"action_type": "create_commitment",
                "summary_template": "Return the borrowed item"},
    )
    assert rule.state == "disabled"
    event = {"stream": "captures", "text": "borrowed Rae's recorder"}
    # Disabled: no-op, nothing recorded, nothing staged.
    assert (await rules.evaluate_rule(session, rule, event))["fired"] is False
    assert rule.dry_run_evaluations == 0
    # Ratify cannot skip dry-run, and non-owners cannot ratify at all.
    with pytest.raises(ValueError, match="dry_run"):
        await rules.ratify_enable(session, owner_user_id=owner.id, rule_id=rule.id)
    with pytest.raises(ValueError, match="not found"):
        await rules.start_dry_run(session, owner_user_id=other.id, rule_id=rule.id)
    # Dry-run: would-fire recorded, zero side effects.
    await rules.start_dry_run(session, owner_user_id=owner.id, rule_id=rule.id)
    with pytest.raises(ValueError, match="dry-run evaluation"):
        await rules.ratify_enable(session, owner_user_id=owner.id, rule_id=rule.id)
    result = await rules.evaluate_rule(session, rule, event)
    assert result == {"fired": False, "state": "dry_run", "would_fire": True}
    assert rule.dry_run_hits == 1 and len(rule.dry_run_log) == 1
    assert await session.scalar(select(ReviewItem)) is None
    # Ratify-enable by owner; firing stages a pending proposal only.
    await rules.ratify_enable(session, owner_user_id=owner.id, rule_id=rule.id)
    assert rule.state == "enabled" and rule.ratified_at is not None
    result = await rules.evaluate_rule(session, rule, event)
    assert result["fired"] is True
    import uuid as _uuid
    item = await session.get(ReviewItem, _uuid.UUID(result["review_item_id"]))
    assert item is not None and item.status == "pending"
    assert item.payload["rule_id"] == str(rule.id)
    # Non-matching event does not fire.
    result = await rules.evaluate_rule(
        session, rule, {"stream": "captures", "text": "bought milk"})
    assert result["fired"] is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_area_scope_still_enforced_with_finer_grant(
    session: AsyncSession,
) -> None:
    owner = await _owner(session, "area-owner")
    area = LifeArea(user_id=owner.id, slug="school", name="School")
    other_area = LifeArea(user_id=owner.id, slug="home", name="Home")
    session.add_all([area, other_area])
    await session.commit()
    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="school-only",
        area_ids=[area.id], capabilities=["read"],
        stream_types=["commitments"], mode="read",
    )
    data, err = await _call(session, grant, "lifelog_commitments",
                            {"area_id": str(other_area.id)})
    assert err and "outside" in data["error"].casefold()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_exit_drill_export_restore_continue_forget_revoke(
    session: AsyncSession,
) -> None:
    verdict = await run_exit_drill(session)
    assert verdict["ok"] is True
    assert verdict["steps"]["continue"] is True
    assert verdict["steps"]["forget"] is True
    assert verdict["steps"]["revoke"] is True
    assert verdict["steps"]["export_bytes"] > 0
