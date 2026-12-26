"""BR (BK rows 17/19): ask pipeline stages + DayStory post-checks.

Local/synthetic, fake model only.
"""

import json
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.models.brief import SuppressedTopic
from app.models.processing import TimelineEntry
from app.models.retrieval import SearchDocument
from app.services.ask_pipeline import (
    AskCandidate,
    ask_cap,
    lint_ask,
    phrase_ask,
    run_ask_pipeline,
)
from app.services.day_story import DayEvent, build_day_story, extractive_story
from app.services.summarizer import generate_daily_summary


def _cand(cid, **kw):
    base = dict(
        claim=f"Claim {cid} holds",
        evidence=f"seen in record {cid}",
        why_checked="checked calendar and mail",
        p=0.8, unlocks=5, cost_of_wrong=2,
    )
    base.update(kw)
    return AskCandidate(id=cid, **base)


async def _checker(answered):
    async def check(evidence, candidates):
        check.seen = [c.id for c in candidates]
        return {c.id: c.id in answered for c in candidates}
    return check


@pytest.mark.asyncio
@pytest.mark.unit
async def test_suppression_runs_before_llm_and_ranking():
    # Sam-merge shape: highest value, but collides with suppressed topic.
    sam = _cand("sam", claim="Work Sam is family Sam", p=1.0, unlocks=99)
    ok = _cand("ok")
    checker = await _checker(set())
    result = await run_ask_pipeline(
        [sam, ok], evidence_summary="facts",
        suppression_patterns=["Sam"], answered_checker=checker,
    )
    assert checker.seen == ["ok"]  # suppressed never reaches the model
    assert [a.candidate_id for a in result.selected] == ["ok"]
    assert result.dropped[0]["stage"] == "suppression"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_answered_by_data_dropped_and_ranked_by_value():
    cands = [
        _cand("answered", p=1.0, unlocks=99),
        _cand("low", p=0.5, unlocks=2, cost_of_wrong=1),   # value 1
        _cand("high", p=0.9, unlocks=10, cost_of_wrong=3),  # value 27
        _cand("mid", p=0.8, unlocks=5, cost_of_wrong=2),    # value 8
    ]
    result = await run_ask_pipeline(
        cands, evidence_summary="facts", suppression_patterns=[],
        answered_checker=await _checker({"answered"}),
    )
    assert [a.candidate_id for a in result.selected] == ["high", "mid", "low"]
    assert result.metrics["answered_by_data"] == 1
    assert result.metrics["answered_rate"] == 0.25


@pytest.mark.asyncio
@pytest.mark.unit
async def test_answered_check_fails_closed():
    async def boom(evidence, candidates):
        raise RuntimeError("model down")

    result = await run_ask_pipeline(
        [_cand("a")], evidence_summary="", suppression_patterns=[],
        answered_checker=boom,
    )
    assert result.selected == []
    assert result.dropped[0]["reason"] == "answered_check_unavailable"

    async def partial(evidence, candidates):
        return {}  # missing verdict

    result = await run_ask_pipeline(
        [_cand("a")], evidence_summary="", suppression_patterns=[],
        answered_checker=partial,
    )
    assert result.selected == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_cap_from_principles_not_prompt():
    assert ask_cap("cold") == 3
    assert ask_cap("forming") == 3  # §4.4 <=3/week binds over all_7d=4
    assert ask_cap("cold", already_asked_7d=2) == 1
    assert ask_cap("cold", already_asked_7d=9) == 0
    cands = [_cand(str(i), unlocks=10 - i) for i in range(6)]
    result = await run_ask_pipeline(
        cands, evidence_summary="", suppression_patterns=[],
        answered_checker=await _checker(set()), already_asked_7d=1,
    )
    assert len(result.selected) == 2
    assert sum(d["reason"] == "weekly_cap" for d in result.dropped) == 4


@pytest.mark.asyncio
@pytest.mark.unit
async def test_template_phrasing_and_compound_lint():
    ratify = phrase_ask(_cand("r"))
    assert ratify.options == ("Yes", "Not quite", "No")
    assert "Evidence:" in ratify.text and "Checked:" in ratify.text

    identity = _cand("i", form="identity", claim="Who is Noah in the photos")
    assert phrase_ask(identity).options == ()
    assert lint_ask(identity, phrase_ask(identity)) == []

    compound = _cand(
        "c", form="identity",
        claim="What is her name, and when is the call?",
    )
    assert "compound_question" in lint_ask(compound, phrase_ask(compound))

    two_q = _cand("t", form="identity", claim="Who is Noah? Where does he live?")
    assert "multiple_questions" in lint_ask(two_q, phrase_ask(two_q))

    burden = _cand("b", kind=1)  # questionnaire: not kind-2/3
    result = await run_ask_pipeline(
        [burden], evidence_summary="", suppression_patterns=[],
        answered_checker=await _checker(set()),
    )
    assert result.dropped[0]["reason"] == "kind_not_askable"


def _events():
    return [
        DayEvent("e1", "Morning run by the river", salience=1),
        DayEvent("e2", "Message from Sam about dinner", salience=9),
        DayEvent("e3", "Forms due Monday confirmed received", salience=1,
                 kind="confirmation"),
        DayEvent("e4", "Old soccer practice", salience=9, ended=True),
        DayEvent("e5", "Listened to music", salience=0.1),
        DayEvent("e6", "Decided on the countertop", salience=2, kind="decision"),
    ]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_day_story_llm_over_prefiltered_log():
    async def fake_model(prompt):
        assert "Sam" not in prompt and "soccer" not in prompt  # pre-filtered
        return json.dumps({
            "story": "A river run, forms confirmed, countertop decided.",
            "citations": ["e1", "e3", "e6"],
            "dropped_commitment_ids": [],
        })

    result = await build_day_story(
        _events(), suppression_patterns=["Sam"], model=fake_model,
    )
    assert result.mode == "llm"
    assert result.omission["commitment_change_recall"] == 1.0


@pytest.mark.asyncio
@pytest.mark.unit
async def test_day_story_post_checks_fall_back_extractive():
    async def leaky(prompt):
        return json.dumps({
            "story": "Dinner with Sam, forms done.",
            "citations": ["e3", "nope"],
            "dropped_commitment_ids": [],
        })

    result = await build_day_story(
        _events(), suppression_patterns=["Sam"], model=leaky,
    )
    assert result.mode == "extractive"
    assert "suppressed_topic_leak" in result.post_check_errors
    assert "invalid_citation" in result.post_check_errors
    assert "Sam" not in result.text and "soccer" not in result.text
    # Commitment/change forced into extractive: omission recall 1.0.
    assert {"e3", "e6"} <= set(result.citations)
    assert result.omission["commitment_change_recall"] == 1.0


@pytest.mark.asyncio
@pytest.mark.unit
async def test_day_story_omission_metric_and_model_down():
    async def omitting(prompt):
        return json.dumps({
            "story": "A river run and music.",
            "citations": ["e1", "e5"],
            "dropped_commitment_ids": ["e3"],  # explicit drop is accounted
        })

    result = await build_day_story(
        _events(), suppression_patterns=["Sam"], model=omitting,
    )
    assert result.mode == "extractive"  # e6 silently omitted
    assert "commitment_omitted" in result.post_check_errors

    async def down(prompt):
        raise RuntimeError("no model")

    result = await build_day_story(
        _events(), suppression_patterns=["Sam"], model=down,
    )
    assert result.mode == "extractive"
    assert extractive_story([]).text == ""


@pytest.mark.asyncio
@pytest.mark.integration
async def test_summarizer_model_down_extractive_and_omission(session, mock_user):
    day = "2026-08-12"
    session.add(TimelineEntry(
        owner_user_id=mock_user.id,
        start_time=datetime(2026, 8, 12, 9), end_time=datetime(2026, 8, 12, 10),
        activity="Physics practice", notes="Worksheet questions 7-12",
        logical_date=day,
    ))
    session.add(SuppressedTopic(owner_user_id=mock_user.id, pattern="Sam"))
    session.add(TimelineEntry(
        owner_user_id=mock_user.id,
        start_time=datetime(2026, 8, 12, 11), end_time=datetime(2026, 8, 12, 12),
        activity="Lunch with Sam", logical_date=day,
    ))
    await session.commit()

    with patch(
        "app.services.summarizer.call_llm",
        AsyncMock(side_effect=RuntimeError("down")),
    ):
        summary = await generate_daily_summary(session, day, mock_user.id)
    assert summary.status == "completed"  # fallback, not failed/invisible
    assert "Physics practice" in summary.summary_text
    assert "Sam" not in summary.summary_text
    from sqlmodel import select

    doc = (await session.execute(select(SearchDocument).where(
        SearchDocument.source_type == "daily_summary",
        SearchDocument.source_id == summary.id,
    ))).scalars().first()
    assert doc is not None
    assert doc.metadata_["coverage"]["story_mode"] == "extractive"
    assert doc.metadata_["input_fingerprint"] is None  # retry LLM next run
