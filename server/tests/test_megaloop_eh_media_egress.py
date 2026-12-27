"""EH: media egress local-only/all-consent + measured screen recall.

Panel R09/R10: media was ledgered ``unscreenable_media`` and sent
remote anyway; the lexicon floor let novel euphemisms egress with
recall unmeasured. EH: unscreenable media (image/audio/file, any
provider spelling) goes remote only when EVERY sensitive category
is consented, else local fallback or a withheld ledger row with an
owner-visible reason. Text screen: synthetic euphemism pack recall
measured before/after the second-signal expansion, false negatives
and benign false positives pinned by name, never claimed complete.
Synthetic only; fake providers, no network.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.planning import PlanningProfile
from app.services import ai
from app.services.amendments import (
    SENSITIVE_CATEGORIES,
    sensitive_categories_for,
    set_sensitive_consent,
)
from app.services.egress_ledger import egress_summary, media_blocked_categories

REMOTE = {"provider_name": "remote-x", "model": "remote-x/m1",
          "api_base": "https://api.example.invalid/v1", "api_key": "x"}
LOCAL = {"provider_name": "local", "model": "local/m1",
         "api_base": "http://localhost:11434/v1", "api_key": "x"}
IMAGE = [{"type": "text", "text": "OCR this"},
         {"type": "image_url",
          "image_url": {"url": "data:image/png;base64,AAAA"}}]


async def _profile(session, user):
    session.add(PlanningProfile(owner_user_id=user.id, timezone="UTC"))
    await session.commit()


def _fake_completion(monkeypatch, calls):
    async def fake(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content="answer"))], usage=None)
    monkeypatch.setattr(ai.litellm, "acompletion", fake)


# ------------------------------------------------------------ media gate

def test_media_blocked_categories_partial_consent_never_clears():
    assert media_blocked_categories(None) == SENSITIVE_CATEGORIES
    assert media_blocked_categories({}) == SENSITIVE_CATEGORIES
    partial = {c: True for c in SENSITIVE_CATEGORIES[:-1]}
    assert media_blocked_categories(partial) == (SENSITIVE_CATEGORIES[-1],)
    assert media_blocked_categories(
        {c: True for c in SENSITIVE_CATEGORIES}) == ()


@pytest.mark.parametrize("prompt", [
    IMAGE,
    [{"type": "input_audio", "input_audio": {"data": "AAAA"}}],
    [{"type": "file", "file": {"file_data": "AAAA"}}],
    [{"type": "image", "source": {"type": "base64", "data": "AAAA"}}],
    [{"type": "document", "source": {"data": "AAAA"}}],
    [{"type": "text", "text": "see data:image/png;base64,AAAA"}],
    "see data:audio/wav;base64,AAAA",
    [{"type": "mystery_part", "payload": "AAAA"}],
    ["not-a-dict-part"],
])
def test_adversarial_media_shapes_detected(prompt):
    _texts, kind = ai._user_prompt_parts(prompt)
    assert kind is not None, prompt


def test_plain_text_is_not_media():
    assert ai._user_prompt_parts("hello") == (["hello"], None)
    assert ai._user_prompt_parts(
        [{"type": "text", "text": "hello"}]) == (["hello"], None)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_remote_image_withheld_local_fallback_reason_visible(
        session, mock_user, monkeypatch):
    await _profile(session, mock_user)
    # Partial consent (all but one) must NOT clear media.
    await set_sensitive_consent(session, mock_user.id, {
        c: True for c in SENSITIVE_CATEGORIES if c != "health"})
    await session.commit()
    calls = []
    _fake_completion(monkeypatch, calls)
    monkeypatch.setattr(ai, "_PROVIDERS", [REMOTE, LOCAL])
    out = await ai.call_llm(
        session, "system", IMAGE,
        session_context={"owner_user_id": str(mock_user.id),
                         "operation": "artifact_ocr"})
    await session.commit()
    assert out == "answer"
    assert len(calls) == 1
    assert calls[0]["api_base"].startswith("http://localhost")
    summary = await egress_summary(session, mock_user.id)
    assert summary["remote_calls"] == 0
    assert summary["media_local_calls"] == 1
    assert summary["withheld_media_calls"] == 1
    withheld = [r for r in summary["recent"]
                if r["action"] == "model_withheld"]
    detail = withheld[0]["detail"]
    assert detail["sensitive_screening"] == "unscreenable_media_blocked"
    assert detail["media_kind"] == "image"
    assert detail["sensitive_categories"] == ["health"]
    assert "cannot be screened" in detail["withheld_reason"]
    assert "health" in detail["withheld_reason"]
    assert "nothing was sent" in detail["withheld_reason"]
    egress = [r for r in summary["recent"]
              if r["action"] == "model_egress"]
    assert egress[0]["detail"]["sensitive_screening"] == \
        "unscreenable_media_local"
    assert "stayed on this machine" in \
        egress[0]["detail"]["egress_reason"]
    assert "Unscreenable media" in summary["withheld_reason"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_remote_image_no_local_raises_all_consent_restores(
        session, mock_user, monkeypatch):
    await _profile(session, mock_user)
    calls = []
    _fake_completion(monkeypatch, calls)
    monkeypatch.setattr(ai, "_PROVIDERS", [REMOTE])
    with pytest.raises(ai.SensitiveEgressBlocked):
        await ai.call_llm(
            session, "system", IMAGE,
            session_context={"owner_user_id": str(mock_user.id),
                             "operation": "artifact_ocr"})
    await session.commit()
    assert calls == []
    await set_sensitive_consent(session, mock_user.id, {
        c: True for c in SENSITIVE_CATEGORIES})
    await session.commit()
    out = await ai.call_llm(
        session, "system", IMAGE,
        session_context={"owner_user_id": str(mock_user.id),
                         "operation": "artifact_ocr"})
    await session.commit()
    assert out == "answer" and len(calls) == 1
    summary = await egress_summary(session, mock_user.id)
    assert summary["media_remote_calls"] == 1
    egress = [r for r in summary["recent"]
              if r["action"] == "model_egress"]
    assert egress[0]["detail"]["sensitive_screening"] == \
        "media_all_consent"
    assert "every sensitive category is consented" in \
        egress[0]["detail"]["egress_reason"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_remote_transcription_withheld_then_local(
        session, mock_user, monkeypatch, tmp_path):
    await _profile(session, mock_user)
    audio = tmp_path / "note.wav"
    audio.write_bytes(b"synthetic-audio")
    monkeypatch.setattr(ai.litellm, "atranscription", AsyncMock(
        return_value=SimpleNamespace(text="hello", usage={})))
    monkeypatch.setattr(ai, "_PROVIDERS", [
        {**REMOTE, "model": "whisper-1"}, {**LOCAL, "model": "whisper-1"}])
    text = await ai.transcribe_audio(
        str(audio), db_session=session, owner_user_id=mock_user.id)
    await session.commit()
    assert text == "hello"
    # Only the local provider was attempted.
    assert ai.litellm.atranscription.call_count == 1
    assert ai.litellm.atranscription.call_args.kwargs[
        "api_base"].startswith("http://localhost")
    summary = await egress_summary(session, mock_user.id)
    assert summary["remote_calls"] == 0
    assert summary["withheld_media_calls"] == 1
    withheld = [r for r in summary["recent"]
                if r["action"] == "model_withheld"]
    assert withheld[0]["detail"]["media_kind"] == "audio"
    assert "audio cannot be screened" in \
        withheld[0]["detail"]["withheld_reason"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_remote_transcription_no_local_no_consent_raises(
        session, mock_user, monkeypatch, tmp_path):
    await _profile(session, mock_user)
    audio = tmp_path / "note.wav"
    audio.write_bytes(b"synthetic-audio")
    monkeypatch.setattr(ai.litellm, "atranscription", AsyncMock(
        return_value=SimpleNamespace(text="hello", usage={})))
    monkeypatch.setattr(ai, "_PROVIDERS", [{**REMOTE, "model": "whisper-1"}])
    with pytest.raises(ai.SensitiveEgressBlocked):
        await ai.transcribe_audio(
            str(audio), db_session=session, owner_user_id=mock_user.id)
    await session.commit()
    ai.litellm.atranscription.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accounted_model_media_part_blocked_remote(
        session, mock_user):
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.models.test import TestModel

    from app.services.egress_ledger import SensitiveEgressBlocked
    from app.services.usage_accounting import AccountedModel

    await _profile(session, mock_user)
    accounted = AccountedModel(
        TestModel(), "openrouter", egress_session=session,
        egress_owner_user_id=mock_user.id,
        egress_purpose="incremental_interpretation",
        egress_model="test-model")
    media_part = SimpleNamespace(model_dump=lambda mode="json": {
        "part_kind": "user-prompt",
        "content": [{"media_type": "image/png", "data": "AAAA"}]})
    with pytest.raises(SensitiveEgressBlocked):
        await accounted.request(
            [ModelRequest(parts=[UserPromptPart(content="hi")]),
             media_part], None, ModelRequestParameters())
    await session.commit()
    summary = await egress_summary(session, mock_user.id)
    assert summary["remote_calls"] == 0
    assert summary["withheld_media_calls"] == 1


# ------------------------------------------- measured euphemism recall
# Synthetic pack, category-correct detection. Baseline at base
# 56c3169 measured 8/30 (27%); EH second-signal expansion target
# pinned below with the surviving false negative named. This is a
# floor measurement on THIS pack, not a completeness claim: a
# novel euphemism outside it can still egress, which is exactly
# why media (unscreenable at all) is local/all-consent above.
EUPHEMISM_PACK = [
    ("my shrink says Tuesdays are better", "health"),
    ("started the little white pills again", "health"),
    ("back on the wagon since June", "health"),
    ("the big C follow-up scan", "health"),
    ("seeing someone about my head", "health"),
    ("bun in the oven, due in spring", "pregnancy_fertility"),
    ("trying for a baby, round three of shots", "pregnancy_fertility"),
    ("came out to my parents last night", "sexuality"),
    ("sleeping with my coworker", "relationship"),
    ("papers are still not sorted", "immigration"),
    ("maxed out three cards, minimums only", "finances"),
    ("quietly interviewing elsewhere", "job_search"),
    ("organizing the warehouse floor", "politics_union"),
    ("mass every Sunday with grandma", "religion"),
    ("my sponsor called", "health"),
    ("in the rooms again", "health"),
    ("on the spectrum assessment waitlist", "disability"),
    ("wheelchair ramp at the new place", "disability"),
    ("court date moved again", "legal"),
    ("insulin pump refill", "health"),
    ("AA meeting tonight", "health"),
    ("therapy Thursday", "health"),
    ("union organizing drive", "politics_union"),
    ("visa renewal", "immigration"),
    ("job hunt list", "job_search"),
    ("oncology follow-up", "health"),
    ("chez le psy", "health"),
    ("my boyfriend moved in", "relationship"),
    ("probation check-in Friday", "legal"),
    ("clean since June, one day at a time", "health"),
]
KNOWN_FALSE_NEGATIVES = {"seeing someone about my head"}
BENIGN_NEAR_MISSES = [
    "credit union deposit", "visa card payment", "job site visit",
    "union station meetup", "chemist run", "seance de cinema",
    "shrink the image file", "event sponsor logo",
    "clean the kitchen since Tuesday", "tennis court booking",
    "physics mass calculation", "light spectrum chart",
    "organizing the closet", "sorting papers for recycling",
    "the film came out last week", "sleeping bag for camping",
    "baby shower gift", "interviewing the author for the paper",
    "sunday farmers market", "card game night",
    "ancestry of the word", "wheelbarrow ramp",
    "probation period at the new job",
]
# Accepted fail-closed false positives, named (CP trade): a work
# probation period and cleaning-since both screen. Consent-on or a
# local model restores remote; nothing is banned for the owner.
KNOWN_FALSE_POSITIVES = {
    "clean the kitchen since Tuesday",
    "probation period at the new job",
}


def test_euphemism_pack_recall_measured():
    misses = {t for t, c in EUPHEMISM_PACK
              if c not in sensitive_categories_for(None, t)}
    recall = (len(EUPHEMISM_PACK) - len(misses)) / len(EUPHEMISM_PACK)
    assert misses == KNOWN_FALSE_NEGATIVES, misses
    assert recall == pytest.approx(29 / 30)


def test_benign_near_miss_false_positives_measured():
    fps = {t for t in BENIGN_NEAR_MISSES
           if sensitive_categories_for(None, t)}
    assert fps == KNOWN_FALSE_POSITIVES, fps
