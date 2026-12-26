"""Anti-hardcode counterexamples (megaloop audit G1).

Every new regex clause must ship with a non-school, non-English
counterexample or it does not ship. These fixtures are the lives the
old hardcode silently failed: a night-shift nurse, a French board,
rent/visa/shift-swap obligations, CJK and accented names. They pin the
demotions from the audit's tonight list — Unicode identity, flag-not-
block far future, raw ontology preservation, abstention second pass —
so a future clause cannot re-narrow the system to one homework board.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.services.abstention import has_date_hint, maybe_surface_abstention, obligation_like
from app.services.context import normalize_slug
from app.services.inbox import _other_person_obligation
from app.services.kernel import create_entity, get_current_entity_by_name
from app.services.ontology import ontology_registry
from app.services.textnorm import canonical_key, legacy_ascii_key, slugify, tokens

NOW = datetime.now(UTC).replace(tzinfo=None)
ZONE = "America/Vancouver"


# --- B1/B3: Unicode identity -------------------------------------------------

@pytest.mark.unit
def test_accented_and_cjk_names_tokenize_intact() -> None:
    assert tokens("Février") == ["février"]
    assert canonical_key("Renée O'Brien") == "renée o brien"
    # Spaceless CJK stays one token instead of vanishing to "" (the old
    # [a-z0-9]+ key collided every CJK name into one empty identity).
    assert canonical_key("田中健") == "田中健"
    assert canonical_key("محمد علي") == "محمد علي"
    assert canonical_key("Анна Смирнова") == "анна смирнова"
    # ASCII keys are byte-identical to the old tokenizer: no migration.
    assert canonical_key("VS-Code 7") == legacy_ascii_key("VS-Code 7") == "vs code 7"


@pytest.mark.unit
def test_unicode_slugs_do_not_fragment_or_collide() -> None:
    assert slugify("Santé mentale") == "santé-mentale"
    assert normalize_slug("Santé") == "santé"
    assert normalize_slug("健康") == "健康"
    # Old slug for Santé was "sant", colliding with a real "Sant" area.
    assert normalize_slug("Santé") != normalize_slug("Sant")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cjk_entity_identity_and_legacy_key_fallback(
    session: AsyncSession, mock_user: User,
) -> None:
    entity = await create_entity(
        session, "person", "田中健", owner_user_id=mock_user.id)
    await session.commit()
    assert entity.canonical_key == "田中健"
    found = await get_current_entity_by_name(
        session, "person", "田中健", owner_user_id=mock_user.id)
    assert found is not None and found.id == entity.id

    # A row written before the Unicode tokenizer carries the fragmented
    # ASCII key; lookup by the real name still finds it (no fork).
    legacy = await create_entity(
        session, "person", "Renée", owner_user_id=mock_user.id)
    legacy.canonical_key = legacy_ascii_key("Renée")
    session.add(legacy)
    await session.commit()
    found = await get_current_entity_by_name(
        session, "person", "Renée", owner_user_id=mock_user.id)
    assert found is not None and found.id == legacy.id


# --- A1/A4/B4: non-school, non-English obligations ---------------------------

@pytest.mark.unit
def test_obligation_hint_covers_rent_and_french() -> None:
    assert obligation_like("Rent due Fri, pay landlord")
    assert obligation_like("Loyer à remettre vendredi")
    assert obligation_like("Échéance le 3 mars: renouvellement du passeport")
    # No listed noun, no due phrase: regex stays quiet and the second
    # pass is the safety net — but the date hint must reach it.
    assert not obligation_like("Passport renewal Mar 3")
    assert has_date_hint("Passport renewal Mar 3")
    assert has_date_hint("Quart de nuit à échanger jeudi")
    assert not has_date_hint("Lovely walk with the dog")


@pytest.mark.unit
def test_other_person_check_handles_unicode_names_and_life_nouns() -> None:
    assert _other_person_obligation("Renée's invoice", "", None)
    assert _other_person_obligation("田中's report", "", None)
    assert _other_person_obligation("Client's invoice due Friday", "", None)
    assert _other_person_obligation("Maya\u2019s history essay", "", None)
    # Not another person: role possessives and weekdays stay quiet.
    assert not _other_person_obligation("Teacher's assignment", "", None)
    assert not _other_person_obligation("Friday's exam review", "", None)
    assert not _other_person_obligation("Lab report due Friday", "", None)


async def _capture(session: AsyncSession, user: User, text: str) -> Capture:
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, timezone=ZONE, text_content=text)
    session.add(capture)
    await session.commit()
    return capture


@pytest.mark.asyncio
@pytest.mark.integration
async def test_second_pass_surfaces_what_regex_misses(
    session: AsyncSession, mock_user: User,
) -> None:
    """Night-shift nurse: regex knows no noun for this; model check does."""
    text = "Shift swap with Priya needs confirming by Thu, night rotation"
    assert not obligation_like(text)
    capture = await _capture(session, mock_user, text)

    async def checker(_session, _capture, body):
        assert body == text
        return {"owed": True, "quote": "Shift swap with Priya"}

    item = await maybe_surface_abstention(
        session, capture, tracked_count=0, second_pass=checker)
    await session.commit()
    assert item is not None and item.status == "pending"
    assert item.payload["hint_source"] == "second_pass"
    assert item.payload["second_pass_quote"] == "Shift swap with Priya"
    assert item.payload["gate_outcomes"][-1]["gate"] == "abstention_hint"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_second_pass_silence_and_undated_notes_never_call(
    session: AsyncSession, mock_user: User,
) -> None:
    calls = []

    async def checker(_session, _capture, body):
        calls.append(body)
        return None

    dated = await _capture(session, mock_user, "Concert tickets for Mar 3, yay")
    assert await maybe_surface_abstention(
        session, dated, tracked_count=0, second_pass=checker) is None
    assert len(calls) == 1  # dated + unrecognized: exactly one check

    undated = await _capture(session, mock_user, "Lovely walk with the dog")
    assert await maybe_surface_abstention(
        session, undated, tracked_count=0, second_pass=checker) is None
    assert len(calls) == 1  # undated ordinary note: no model call


# --- E1/E2: ontology raw preservation ----------------------------------------

@pytest.mark.unit
def test_ontology_additive_types_predicates_and_raw_preservation() -> None:
    for entity_type in ("routine", "pet", "medication", "vehicle", "subscription"):
        canonical, known = ontology_registry.normalize_entity_type(entity_type)
        assert (canonical, known) == (entity_type, True)
    for predicate in ("works_at", "attends"):
        canonical, known = ontology_registry.normalize_predicate(predicate)
        assert (canonical, known) == (predicate, True)
    # Unknown still coerces for querying, but the raw claim survives.
    detailed = ontology_registry.normalize_entity_type_detailed("houseplant")
    assert detailed == {"canonical": "concept", "raw": "houseplant", "known": False}
    detailed = ontology_registry.normalize_predicate_detailed("watered_by")
    assert detailed == {"canonical": "relates_to", "raw": "watered_by", "known": False}


# --- G3: gate-outcome calibration stamp --------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_decision_stamps_gate_outcome_for_calibration(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.inbox import decide_review_item, obligation_previews
    from tests.test_inbox_trust import seed_obligation

    session.add(mock_user)
    await session.commit()
    # Far-future visa renewal: flag-only since audit D7, bulk-confident.
    item = await seed_obligation(
        session, mock_user, title="Visa renewal appointment",
        due_expression="due March 3, 2028", context="Life admin")
    preview = (await obligation_previews(session, [item]))[item.id]
    assert "far_future" in preview["flags"]
    assert preview["blockers"] == [], preview
    assert preview["confident"] is True

    await decide_review_item(session, item, "accept", {})
    await session.commit()
    outcomes = item.payload["gate_outcomes"]
    assert outcomes[-1]["gate"] == "review_decision"
    assert outcomes[-1]["outcome"] == "accept"
    assert "far_future" in outcomes[-1]["flags"]
    assert outcomes[-1]["threshold"] == 0.8
    assert uuid.UUID(str(item.id))  # sanity: real item
