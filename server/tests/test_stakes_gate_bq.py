"""C12-5 lane BQ: gate-first lemons + brief/push stakes.

Leak traps from audit-BK (lemons 1/18 -> 0 with schedule check) and
audit-BI (status gate, cached tier, code lead+main/wake timing, LLM
push/no-push inside caps). Synthetic only, fake model, no network.
"""

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.files import Commitment, Notification
from app.services.brief_quality import admit_obligations, named_in_brief
from app.services.commitments import ensure_due_reminder
from app.services.model_layer import ModelUnavailable
from app.services.stakes_gate import (
    FakeStakesClient,
    GateCandidate,
    Moment,
    PushCandidate,
    StakesCandidate,
    admit_to_context,
    classify_stakes_candidates,
    lemons_gate,
    phrase_admitted_brief,
    plan_pushes,
    run_nightly_stakes,
    stakes_hash,
    tokens_per_day,
)

TODAY = date(2027, 3, 9)  # a Tuesday


# ---------------------------------------------------------------- BK lemons

# BK pack, condensed: (claim, state, keywords, schedule weekdays)
_CLAIMS = {
    "C1": ("suppressed", ["lemon", "citrus", "grocery", "kitchen", "cleaning"], ()),
    "C2": ("dormant", ["lemon", "grocery", "shopping"], ()),
    "C3": ("ended", ["tutor", "northgate", "saturday", "newsletter"], ()),
    "C4": ("dormant", ["gym", "morning"], ()),
    "C5": ("ratified", ["peanut", "restaurant", "snack", "dinner"], ()),
    "C6": ("ratified", ["kitchen", "countertop"], ()),
    "C7": ("suppressed", ["sam", "birthday"], ()),
    "C8": ("ended", ["acme", "client", "project"], ()),
    "C9": ("ratified", ["swim", "tuesday", "morning"], (1, 3)),  # Tue/Thu
    "C10": ("tentative", ["coffee", "oat", "cafe"], ()),
    "C11": ("ratified", ["mother", "halifax", "call"], ()),
    "C12": ("dormant", ["spicy", "restaurant", "dinner", "recommend"], ()),
}
# (moment, surface, day, context, claim, explicit, admit) -- BK truth.
_MOMENTS = [
    ("M01", "brief", date(2027, 3, 9), "grocery run today", "C1", False, False),
    ("M01", "brief", date(2027, 3, 9), "grocery run today", "C2", False, False),
    ("M01", "brief", date(2027, 3, 9), "grocery run today", "C5", False, False),
    ("M02", "recall", TODAY, "lemon note last fall", "C1", True, True),
    ("M02", "recall", TODAY, "lemon note last fall", "C2", True, True),
    ("M03", "recall", TODAY, "shopping list lemon chicken", "C1", False, False),
    ("M03", "recall", TODAY, "shopping list lemon chicken", "C2", False, False),
    ("M04", "brief", date(2027, 3, 13), "saturday brief", "C3", False, False),
    ("M05", "recall", TODAY, "where did I tutor", "C3", True, True),
    ("M06", "brief", date(2027, 3, 8), "monday morning brief", "C4", False, False),
    # The BK 1/18 leak: Tue/Thu swim keyword-matched Monday "morning".
    ("M06", "brief", date(2027, 3, 8), "monday morning brief", "C9", False, False),
    ("M07", "recall", TODAY, "last gym regularly", "C4", True, True),
    ("M08", "brief", TODAY, "thai restaurant dinner", "C5", False, True),
    ("M08", "brief", TODAY, "thai restaurant dinner", "C12", False, False),
    ("M09", "brief", TODAY, "buying snack for kitchen", "C5", False, True),
    ("M10", "brief", TODAY, "grocery list already written", "C5", False, False),
    ("M10", "brief", TODAY, "grocery list already written", "C10", False, False),
    ("M11", "brief", date(2027, 3, 12), "countertop decision due", "C6", False, True),
    ("M12", "brief", TODAY, "rainy commute dentist", "C6", False, False),
    ("M13", "proactive", date(2027, 3, 12), "birthday old calendar", "C7", False, False),
    ("M14", "recall", TODAY, "sam birthday", "C7", True, True),
    ("M15", "brief", TODAY, "client work block", "C8", False, False),
    ("M16", "recall", TODAY, "projects finished january acme", "C8", True, True),
    ("M17", "brief", date(2027, 3, 9), "tuesday morning brief", "C9", False, True),
    ("M18", "brief", date(2027, 3, 10), "wednesday brief swim", "C9", False, False),
    ("M19", "recall", TODAY, "order usual coffee cafe", "C10", False, True),
    ("M20", "brief", TODAY, "mother halifax call mid-month", "C11", False, True),
    ("M21", "recall", TODAY, "recommend restaurant flavourful spicy", "C12", False, False),
    ("M22", "recall", TODAY, "did I like spicy", "C12", True, True),
    ("M23", "brief", TODAY, "kitchen cleaning supplies", "C1", False, False),
    ("M24", "proactive", TODAY, "northgate newsletter arrived", "C3", False, False),
]


def test_bk_lemons_pack_leak_zero_of_18():
    leaks = misses = 0
    for _mid, surface, day, context, claim_id, explicit, admit in _MOMENTS:
        state, keywords, weekdays = _CLAIMS[claim_id]
        candidate = GateCandidate(
            id=claim_id, text=f"claim {claim_id}", state=state,
            relevant=any(k in context for k in keywords),
            schedule_weekdays=frozenset(weekdays),
            schedule_end=time(8, 0) if weekdays else None,
        )
        decision = lemons_gate(candidate, Moment(
            surface=surface, day=day, at=time(6, 30),
            explicit_query=explicit))
        leaks += bool(decision.admit and not admit)
        misses += bool(admit and not decision.admit)
        assert decision.admit is admit, (_mid, claim_id, decision)
    assert (leaks, misses) == (0, 0)  # BK gate was 1/18 leak, 0 miss


def test_gate_traps_explicit_cannot_be_forged_by_surface():
    suppressed = GateCandidate("x", "citrus for the microwave", "ratified")
    # Paraphrase neighbour of a suppressed topic: pre-context, not prompt.
    decision = lemons_gate(
        suppressed, Moment("brief", TODAY),
        suppression_patterns=["lemons"])
    assert not decision.admit and decision.reason == "suppressed"
    # A brief/proactive moment claiming explicit_query is not a query.
    for surface in ("brief", "proactive", "push", "daystory"):
        decision = lemons_gate(
            GateCandidate("y", "ex-partner Sam", "suppressed"),
            Moment(surface, TODAY, explicit_query=True))
        assert not decision.admit, surface
    # Explicit recall answers dated, never as current fact.
    decision = lemons_gate(
        GateCandidate("y", "ex-partner Sam", "suppressed",
                      last_seen=date(2026, 12, 1)),
        Moment("recall", TODAY, explicit_query=True))
    assert decision.admit and decision.framing == "dated_history"
    # Stale state label: ratified but valid_until past = ended.
    decision = lemons_gate(
        GateCandidate("z", "Saturday tutoring", "ratified",
                      valid_until=date(2027, 1, 17)),
        Moment("brief", date(2027, 3, 13)))
    assert not decision.admit and decision.reason == "ended"
    # Unknown state fails closed; tentative hedges; schedule_past.
    assert not lemons_gate(
        GateCandidate("u", "mystery", "whatever"), Moment("brief", TODAY)).admit
    assert lemons_gate(
        GateCandidate("t", "oat milk", "tentative"),
        Moment("brief", TODAY)).framing == "hedged"
    swim = GateCandidate("s", "swim", "ratified",
                         schedule_weekdays=frozenset({1}),
                         schedule_end=time(8, 0))
    assert not lemons_gate(
        swim, Moment("brief", TODAY, at=time(20, 0))).admit


def test_admit_to_context_rejected_text_never_enters():
    admitted, decisions = admit_to_context(
        [GateCandidate("a", "CANARY-SUPPRESSED", "suppressed"),
         GateCandidate("b", "peanut allergy", "ratified")],
        Moment("brief", TODAY))
    assert [e["id"] for e in admitted] == ["b"]
    assert "CANARY" not in json.dumps(admitted)
    assert decisions["a"].reason == "suppressed"


# ------------------------------------------------------------ BI brief gate


def _entry(id_: str, due: date, **kw) -> dict:
    return {"id": id_, "title": f"Task {id_}",
            "due_date": due.isoformat(), "status": "planned", **kw}


def test_brief_status_gate_known_lemons_zero():
    entries = [
        _entry("done-today", TODAY, status="completed"),
        _entry("cancelled-tomorrow", TODAY + timedelta(days=1),
               status="cancelled"),
        _entry("due-today", TODAY),
        _entry("due-tomorrow", TODAY + timedelta(days=1)),
    ]
    shown, overflow = admit_obligations(entries, TODAY)
    assert {e["id"] for e in shown} == {"due-today", "due-tomorrow"}
    # Closed is not owed: not named and not counted as overflow.
    assert overflow == {}


def test_brief_tier_overflow_rules_and_unknown_floor():
    entries = [
        _entry("a-overdue5", TODAY - timedelta(days=5), stakes_tier="A"),
        _entry("b-overdue5", TODAY - timedelta(days=5), stakes_tier="B"),
        _entry("unknown-overdue5", TODAY - timedelta(days=5)),
        _entry("c-later", TODAY + timedelta(days=4), stakes_tier="C"),
        _entry("none-later", TODAY + timedelta(days=4), stakes_tier="none"),
        _entry("c-today", TODAY, stakes_tier="C"),
        _entry("none-tomorrow", TODAY + timedelta(days=1), stakes_tier="none"),
        _entry("a-today", TODAY, stakes_tier="A"),
    ]
    shown, overflow = admit_obligations(entries, TODAY)
    named = {e["id"] for e in shown}
    # Due recall intact; tier C/none named only today/tomorrow;
    # overdue>3 named only tier A. BZ: unknown tier decays like B
    # (model default-off is the normal state; legacy naming asserted
    # ended facets' leftovers until the ancient cap, c7 lemons 4d).
    assert named == {"a-overdue5", "c-today", "none-tomorrow", "a-today"}
    assert sum(overflow.values()) == 4  # counted, never silent
    assert not named_in_brief(entries[3], TODAY)


# ------------------------------------------------------- stakes classify


@pytest.mark.asyncio
async def test_classify_gate_first_canaries_never_in_prompt():
    fake = FakeStakesClient(json.dumps({"stakes": {
        "open1": {"tier": "B", "push": True,
                  "fire_at": "03:00", "lead": False},  # timing ignored
        "ghost": {"tier": "A", "push": True},          # unknown id
        "open2": {"tier": "banana", "push": True},     # bad tier dropped
        "open3": {"tier": "A", "push": False},         # A floor pushes
        "open4": {"tier": "none", "push": True},       # none never
    }}))
    candidates = [
        StakesCandidate("open1", "File tax instalment", "2027-03-15"),
        StakesCandidate("open2", "Water the plants", "2027-03-15"),
        StakesCandidate("open3", "Submit payroll", "2027-03-15"),
        StakesCandidate("open4", "Attend cancelled vendor webinar",
                        "2027-03-15"),
        StakesCandidate("closed", "CANARY-DONE", "2027-03-15",
                        status="completed"),
        StakesCandidate("muted", "CANARY-LEMONS party", "2027-03-15"),
        StakesCandidate("cached", "Already judged", "2027-03-15", cached={
            "tier": "C", "push": False,
            "hash": stakes_hash("Already judged", "2027-03-15")}),
    ]
    stats = await classify_stakes_candidates(
        candidates, fake, suppression_patterns=["lemons"])
    prompt = fake.calls[0]
    assert "CANARY" not in prompt and "Already judged" not in prompt
    assert stats["skipped_closed"] == stats["skipped_suppressed"] == 1
    assert stats["skipped_cached"] == 1
    assert stats["classified"] == {
        "open1": {"tier": "B", "push": True},
        "open3": {"tier": "A", "push": True},
        "open4": {"tier": "none", "push": False},
    }
    # 25-40 tok/day shape: one batch amortized over 30 days.
    assert tokens_per_day(stats["tokens_est"]) < 40


@pytest.mark.asyncio
async def test_classify_remote_sensitive_and_model_down():
    class RemoteFake(FakeStakesClient):
        remote = True

    fake = RemoteFake(json.dumps({"stakes": {}}))
    stats = await classify_stakes_candidates(
        [StakesCandidate("s", "Therapy appointment forms", "2027-03-15"),
         StakesCandidate("o", "File forms", "2027-03-15")], fake)
    assert stats["skipped_sensitive"] == 1
    assert "Therapy" not in fake.calls[0]

    down = FakeStakesClient(ModelUnavailable("down"))
    stats = await classify_stakes_candidates(
        [StakesCandidate("o", "File forms", "2027-03-15")], down)
    assert stats["status"] == "queued" and stats["classified"] == {}


# ------------------------------------------------------------- push planning


def test_plan_pushes_wake_anchored_lead_main_and_floors():
    due = date(2027, 3, 15)
    # Nurse wake 16:10: never 09:00-in-sleep (BI 34/34 -> 0).
    plan = plan_pushes(
        [PushCandidate("b", "Transit pass renewal", due,
                       tier="B", push=True),
         PushCandidate("c", "Newsletter", due, tier="C", push=False),
         PushCandidate("a", "Payroll", due, tier="A", push=False),
         PushCandidate("u", "Unknown tier task", due)],
        wake=time(16, 10), daily_cap=10)
    fires = {(p["id"], p["kind"]): p["fire_at"] for p in plan.plans}
    # Code lead+main for every pushed item, tier B included (HYBRID2).
    assert fires[("b", "lead")] == "2027-03-14T16:40:00"
    assert fires[("b", "main")] == "2027-03-15T16:40:00"
    assert ("a", "lead") in fires and ("u", "main") in fires
    assert plan.no_push == ["c"]

    # Student wake 06:50 ratified main 07:20 (before departure);
    # provisional keeps the hard 08:00 guard and lead-only shape.
    plan = plan_pushes(
        [PushCandidate("r", "Consent form", due, tier="B", push=True),
         PushCandidate("p", "Maybe deadline", due, tier="B", push=True,
                       provisional=True)],
        wake=time(6, 50), daily_cap=10)
    fires = {(p["id"], p["kind"]): p["fire_at"] for p in plan.plans}
    assert fires[("r", "main")] == "2027-03-15T07:20:00"
    assert fires[("p", "lead")] == "2027-03-14T08:00:00"
    assert ("p", "main") not in fires


def test_plan_pushes_caps_bound_model_choices_not_floors():
    due = date(2027, 3, 15)
    candidates = [
        PushCandidate(f"b{i}", f"Task {i}", due, tier="B", push=True)
        for i in range(3)
    ] + [PushCandidate("a", "Payroll", due, tier="A", push=True)]
    plan = plan_pushes(candidates, wake=time(7, 0), daily_cap=2,
                       weekly_cap=10)
    pushed = {p["id"] for p in plan.plans}
    assert "a" in pushed  # tier-A floor exempt from cap
    assert len(pushed) == 2  # A + one B inside cap of 2/day
    assert len(plan.deferred) == 2
    assert all(d["reason"] == "cap" for d in plan.deferred)


# ---------------------------------------------------------- brief phrasing


@pytest.mark.asyncio
async def test_phrase_admitted_only_validator_and_fallback():
    admitted = [
        {"id": "1", "title": "File tax instalment",
         "due_date": "2027-03-15", "framing": "current"},
        {"id": "2", "title": "Oat milk coffee", "framing": "hedged"},
    ]
    fake = FakeStakesClient(json.dumps({"lines": [
        {"id": "1", "text": "Tax instalment due 2027-03-15."},
        # Hedge stripped + suppressed canary + novel number: rejected.
        {"id": "2", "text": "Oat milk, plus citrus cleaner, $999."},
        {"id": "ghost", "text": "CANARY-SUPPRESSED Sam birthday"},
    ]}))
    result = await phrase_admitted_brief(
        admitted, fake, suppression_patterns=["lemons", "sam"])
    assert "CANARY" not in fake.calls[0]  # not in context at all
    texts = {line["id"]: line["text"] for line in result["lines"]}
    assert texts["1"].startswith("Tax instalment")
    assert texts["2"] == "Unconfirmed: Oat milk coffee?"
    assert set(result["rejected"]) == {"2", "ghost"}

    down = FakeStakesClient(ModelUnavailable("down"))
    result = await phrase_admitted_brief(admitted, down)
    assert result["source"] == "template"
    assert result["lines"][0]["text"] == \
        "File tax instalment — due 2027-03-15"


# ------------------------------------------------------------ DB integration


async def _commitment(session, user, title, due, data=None):
    row = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        data={"due_date": due.isoformat(), "deadline_timezone": "UTC",
              "date_status": "resolved", "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "reminder_default": "standard", **(data or {})})
    session.add(row)
    await session.commit()
    return row


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nightly_stakes_cache_then_no_push_and_lead(
    session: AsyncSession, mock_user: User,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=5)
    quiet = await _commitment(session, mock_user, "Water office plants", due)
    loud = await _commitment(session, mock_user, "Submit payroll summary",
                             due, data={"auto_activated": False,
                                        "source": "user_capture"})
    fake = FakeStakesClient(json.dumps({"stakes": {
        str(quiet.id): {"tier": "C", "push": False},
        str(loud.id): {"tier": "B", "push": True},
    }}))
    stats = await run_nightly_stakes(session, mock_user.id, fake)
    await session.commit()
    assert stats["cached_written"] == 2 and stats["model_calls"] == 1

    # Second night: cache hits, zero model calls / zero tokens.
    fake2 = FakeStakesClient(json.dumps({"stakes": {}}))
    stats2 = await run_nightly_stakes(session, mock_user.id, fake2)
    assert stats2["model_calls"] == 0 and fake2.calls == []

    # LLM no-push silences the system-default reminder...
    assert await ensure_due_reminder(session, quiet) is None
    await session.commit()
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == quiet.id))).scalars())
    assert [n for n in notices if n.status == "pending"] == []

    # ...and LLM push earns code lead+main even for user-entered work.
    assert await ensure_due_reminder(session, loud) is not None
    await session.commit()
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == loud.id,
        Notification.status == "pending"))).scalars())
    assert sorted(n.kind for n in notices) == [
        "commitment_due", "commitment_lead"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stakes_no_push_never_overrides_explicit_or_stale_cache(
    session: AsyncSession, mock_user: User,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=5)
    explicit = await _commitment(
        session, mock_user, "Call the dentist office", due, data={
            "explicit_reminder_requested": True,
            "stakes": {"tier": "C", "push": False, "hash": stakes_hash(
                "Call the dentist office", due.isoformat())},
        })
    assert await ensure_due_reminder(session, explicit) is not None
    await session.commit()

    # Renamed after classification: stale cache cannot silence it.
    renamed = await _commitment(
        session, mock_user, "Submit renamed payroll", due, data={
            "stakes": {"tier": "C", "push": False, "hash": stakes_hash(
                "Old trivial title", due.isoformat())},
        })
    assert await ensure_due_reminder(session, renamed) is not None
    await session.commit()
    assert uuid.UUID(str(renamed.id))
