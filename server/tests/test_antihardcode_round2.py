"""Anti-hardcode round 2 (REAUDIT-c3 ranked list, cycle 4 impl U).

Calibration snapshots, Unicode sweep N1/N2, school default-off +
proposal, open-loop demotion, keyword logit cap, sensitive lexicon
single-source + FR, hades deletion, artifacts demotion subset.
Synthetic data only.
"""

import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea
from app.models.inference import InferredStructure
from app.models.open_loops import OpenLoop
from app.services import open_loops as loops_svc
from app.services.amendments import (
    check_and_record_ask,
    record_ask_verdict,
    sensitive_category_for,
    serialize_ask_entry,
)
from app.services.artifacts import (
    ExtractedCommitment,
    ExtractedEntity,
    ExtractedMemory,
    _meaningful_entity,
    _sanitize_memory,
)
from app.services.gate_log import log_gate_outcome
from app.services.inference import (
    KEYWORD_LOGIT_CAP,
    _kind_distribution,
    _norm_tokens,
    calibration_snapshot,
)
from app.services.inference_signals import UnitFeatures, tokenize
from app.services.school_support import SchoolCaptureObserver, school_active
from app.services.textnorm import canonical_key, slugify

NOW = datetime(2027, 1, 4, 15, 0)


async def _user(session) -> User:
    user = User(username=f"u{uuid.uuid4().hex[:8]}",
                hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    return user


# --- 1. calibration snapshots -------------------------------------------

@pytest.mark.unit
def test_gate_log_record_is_joinable():
    record = log_gate_outcome(
        "bulk_accept", "skipped", score=0.81, threshold=0.8,
        model="reader-x", prompt_version="v3",
        reader_confidence_raw=0.83, subject_type="capture",
        subject_id="abc", ask_entry_id="def",
        snapshot={"existence_confidence": 0.81},
    )
    assert record["model"] == "reader-x"
    assert record["prompt_version"] == "v3"
    assert record["reader_confidence_raw"] == 0.83
    assert record["subject_id"] == "abc"
    assert record["ask_entry_id"] == "def"
    assert record["snapshot"] == {"existence_confidence": 0.81}


@pytest.mark.unit
def test_calibration_snapshot_captures_decision_time_scores():
    structure = InferredStructure(
        owner_user_id=uuid.uuid4(), kind="education", label="Santé",
        derivation_key="k", detector="org_role", detector_version=2,
        existence_confidence=0.82, label_confidence=0.61,
        confidence_components={"prior": -1.5, "schedule": 2.2,
                               "ceiling": 0.84},
        pattern={"kind_distribution": {"education": 0.61,
                                       "employment": 0.39},
                 "runner_up_kind": "employment",
                 "keyword_logits_capped": {"education": {
                     "keyword_raw": 6.9, "keyword_capped": 1.0,
                     "structural": 1.3}}},
        evidence_day_count=12, source_kinds=["calendar", "email"],
    )
    snap = calibration_snapshot(
        structure, card={"existence_band": "likely",
                         "label_band": "likely"})
    assert snap["existence_confidence"] == 0.82
    assert snap["label_confidence"] == 0.61
    assert snap["detector"] == "org_role"
    assert snap["ceilings"] == {"ceiling": 0.84}
    assert snap["runner_up_kind"] == "employment"
    assert snap["runner_up_confidence"] == 0.39
    assert snap["value_inputs"]["unlocks"] == 3
    assert snap["bands_shown"] == {"existence_band": "likely",
                                   "label_band": "likely"}
    assert "label" not in snap  # content-free


@pytest.mark.asyncio
@pytest.mark.unit
async def test_ask_ledger_snapshot_survives_verdict_and_mutation(session):
    user = await _user(session)
    subject = uuid.uuid4()
    snapshot = {"existence_confidence": 0.82, "kind": "education",
                "components": {"schedule": 2.2}}
    entry, reason = await check_and_record_ask(
        session, user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=subject,
        surface="inbox", value_score=1.5, snapshot=snapshot)
    assert reason is None and entry is not None
    # Mutating the caller's dict must not rewrite the ledger row.
    snapshot["existence_confidence"] = 0.01
    await record_ask_verdict(
        session, user.id, subject_type="inferred_structure",
        subject_id=subject, verdict="ratified")
    row = (await session.execute(select(AskLedgerEntry))).scalars().one()
    assert row.verdict == "ratified"
    assert row.snapshot["existence_confidence"] == 0.82
    assert serialize_ask_entry(row)["snapshot"]["kind"] == "education"


# --- 2. Unicode sweep round 2 (N1/N2) ------------------------------------

@pytest.mark.unit
def test_unicode_tokenizers_keep_accented_and_cjk_whole():
    assert "santé" in tokenize("Santé mentale — février")
    assert "février" in tokenize("Santé mentale — février")
    assert tokenize("東京プロジェクト") == frozenset({"東京プロジェクト"})
    assert "здоровье" in tokenize("Здоровье и спорт")
    # ASCII behaviour unchanged.
    assert tokenize("follow-up meeting notes") == frozenset(
        {"follow", "notes"})
    assert loops_svc.topic_tokens("Réunion santé", "東京の会議") == [
        "réunion", "santé", "東京の会議"]
    assert "santé" in _norm_tokens("Santé mentale")
    # N2 keys/slugs: no fragmentation, no empty-key masking.
    assert slugify("Santé mentale") == "santé-mentale"
    assert canonical_key("Santé") == "santé"
    assert slugify("東京大学") == "東京大学"
    assert canonical_key("東京大学") == "東京大学"


# --- 3. school default-off + proposal ------------------------------------

@pytest.mark.asyncio
@pytest.mark.unit
async def test_school_default_off_keyword_proposes_never_creates(session):
    user = await _user(session)
    assert await school_active(session, user.id) is False
    capture = Capture(user_id=user.id, kind="note",
                      text_content="medical exam results",
                      captured_at=NOW)
    session.add(capture)
    await session.flush()
    context = await SchoolCaptureObserver().note_context(
        session, capture, "medical exam results, scholarship research")
    assert context is None
    # No area minted, no link written; a proposal is recorded instead.
    areas = list((await session.execute(select(LifeArea))).scalars())
    links = list((await session.execute(select(ContextLink))).scalars())
    assert areas == [] and links == []
    proposal = capture.classification["school_link_proposal"]
    assert proposal["status"] == "proposed"
    assert proposal["source"] == "keyword"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_school_keyword_links_only_with_active_area(session):
    user = await _user(session)
    area = LifeArea(user_id=user.id, slug="school", name="School",
                    is_active=True)
    session.add(area)
    capture = Capture(user_id=user.id, kind="note",
                      text_content="homework due", captured_at=NOW)
    session.add(capture)
    await session.flush()
    assert await school_active(session, user.id) is True
    context = await SchoolCaptureObserver().note_context(
        session, capture, "homework due Friday")
    assert context is not None
    links = list((await session.execute(select(ContextLink))).scalars())
    assert len(links) == 1 and links[0].life_area_id == area.id
    # Deactivated area: keyword proposes again, never reactivates.
    area.is_active = False
    session.add(area)
    await session.flush()
    assert await school_active(session, user.id) is False
    assert await SchoolCaptureObserver().note_context(
        session, capture, "homework due Friday") is None
    assert area.is_active is False


# --- 4. open-loop demotion ------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.unit
async def test_legacy_auto_ratified_loop_demotes_on_refresh(session):
    user = await _user(session)
    mail = [loops_svc.MessageEvent(
        stream="email", direction="outbound",
        counterparty_key="sam@example.com", counterparty_label="Sam",
        thread_key="t1", subject="Contract",
        text="Could you review the contract?",
        occurred_at=NOW - timedelta(days=4))]
    loop = (await loops_svc.sync_open_loops(
        session, user.id, mail, now=NOW)).created[0]
    assert loop.state == "proposed"
    assert loop.confidence == loops_svc.THREAD_LOOP_CONFIDENCE_ASK
    # Simulate a pre-demotion row: auto-ratified at invented 0.92.
    loop.state = "ratified"
    loop.confidence = 0.92
    session.add(loop)
    await session.commit()
    await loops_svc.sync_open_loops(session, user.id, mail, now=NOW)
    refreshed = await session.get(OpenLoop, loop.id)
    assert refreshed.state == "proposed"
    assert refreshed.confidence == loops_svc.THREAD_LOOP_CONFIDENCE_ASK
    assert refreshed.data["demoted_from_auto_ratified"] is True
    # User ratification is never demoted by refresh.
    await loops_svc.ratify(session, user.id, loop.id)
    await loops_svc.sync_open_loops(session, user.id, mail, now=NOW)
    refreshed = await session.get(OpenLoop, loop.id)
    assert refreshed.state == "ratified"
    assert refreshed.data["ratified_by"] == "user"


@pytest.mark.unit
def test_heuristic_extractor_confidence_is_band():
    mail = [loops_svc.MessageEvent(
        stream="email", direction="outbound",
        counterparty_key="sam@example.com", thread_key="t1",
        text="I'll send the budget spreadsheet by Thursday.",
        occurred_at=NOW)]
    proposals = loops_svc.extract_commitment_proposals(mail)
    assert proposals and proposals[0].extraction_confidence <= 0.60
    assert proposals[0].extraction_confidence < loops_svc.PUSH_MIN_CONFIDENCE


# --- 5. keyword logit cap --------------------------------------------------

def _unit(*, titles, domains, apps=(), people=(), start_hour=9,
          duration_h=1.0, days_ago=0):
    start = datetime(2027, 1, 4, start_hour) - timedelta(days=days_ago)
    return UnitFeatures(
        target_type="session", target_id=uuid.uuid4(), start=start,
        end=start + timedelta(hours=duration_h),
        titles=list(titles), domains=Counter(domains),
        org_domains=set(domains), apps=Counter(apps),
        tokens=Counter(), people=set(people),
    )


@pytest.mark.unit
def test_keyword_stack_capped_cannot_alone_cross_label_gate():
    # Every education keyword hint at once: LMS domain + .edu anchor +
    # course code + class/lecture words. Raw stack would be +6.9.
    units = [_unit(
        titles=["MATH 101 class lecture"],
        domains=["canvas.school.edu"], days_ago=i) for i in range(3)]
    distribution, components = _kind_distribution(
        units, anchor_domain="canvas.school.edu", place_key=None,
        is_home_place=False, org_anchor_count=1)
    edu = components["education"]
    assert edu["keyword_raw"] >= 6.0
    assert edu["keyword_capped"] == KEYWORD_LOGIT_CAP == 1.0
    # Structural evidence here is thin (weekday morning only), so the
    # capped prior stays below the 0.55 label gate.
    assert distribution["education"] < 0.55


@pytest.mark.unit
def test_structural_evidence_still_labels_employment():
    units = [_unit(
        titles=["standup"], domains=["acme.example"],
        apps=["slack"], duration_h=8.0, days_ago=i) for i in range(10)]
    distribution, components = _kind_distribution(
        units, anchor_domain="acme.example",
        place_key="place:office", is_home_place=False,
        org_anchor_count=1)
    assert components["employment"]["keyword_capped"] == 1.0
    assert components["employment"]["structural"] >= 2.5
    assert next(iter(distribution)) == "employment"
    assert distribution["employment"] > 0.55


# --- 6. sensitive lexicon single-source + FR ------------------------------

@pytest.mark.unit
def test_sensitive_lexicon_french_and_partner_guard():
    assert sensitive_category_for("routine", "Thérapie hebdomadaire") == "health"
    assert sensitive_category_for("routine", "Messe du dimanche à l'église") == "religion"
    assert sensitive_category_for("routine", "Réunion syndicale") == "politics_union"
    assert sensitive_category_for("routine", "Dettes et faillite") == "finances"
    assert sensitive_category_for("routine", "Recherche d'emploi") == "job_search"
    assert sensitive_category_for(None, "Ethnic origin project") == "ethnicity"
    # Bare "partner" is work until context says otherwise.
    assert sensitive_category_for("employment", "Partner at Acme Law") is None
    assert sensitive_category_for("routine", "Dinner with my partner") == "relationship"
    # Word boundaries: substring accidents from the old onboarding copy.
    assert sensitive_category_for("project", "Indebtedness study") is None


# --- 7. hades ---------------------------------------------------------------

@pytest.mark.unit
def test_no_hades_in_timeline_markers():
    import pathlib
    source = pathlib.Path("app/services/timeline.py").read_text()
    assert "hades" not in source.casefold()


# --- 8. artifacts demotion subset ------------------------------------------

@pytest.mark.unit
def test_artifacts_model_classification_decides_durability():
    memory = ExtractedMemory(commitments=[
        # Model says not owner's: dropped even though dated + first person.
        ExtractedCommitment(
            title="Submit section B", due_at="2027-01-10T17:00:00",
            confidence=0.97, owner_obligation=False,
            evidence_quote="I need to submit section B by Friday."),
        # Model says owner's, French, no English markers: kept.
        ExtractedCommitment(
            title="Envoyer le rapport", confidence=0.9,
            owner_obligation=True,
            evidence_quote="Je dois envoyer le rapport demain."),
        # Unclassified: English heuristic fallback, marked as such.
        ExtractedCommitment(
            title="Email the TA", confidence=0.97,
            evidence_quote="I need to email the TA."),
        # Unclassified document instruction: dropped by fallback.
        ExtractedCommitment(
            title="Label three tubes", confidence=0.98,
            evidence_quote="Label 3 tubes."),
    ])
    sanitized = _sanitize_memory(memory)
    by_title = {c.title: c for c in sanitized.commitments}
    assert set(by_title) == {"Envoyer le rapport", "Email the TA"}
    assert by_title["Envoyer le rapport"].classification_source == "model"
    assert by_title["Email the TA"].classification_source == "heuristic_fallback"


@pytest.mark.unit
def test_meaningful_entity_format_only():
    # Domain vocabulary no longer decides: chemistry concept survives
    # to confidence/grounding/ratification.
    assert _meaningful_entity("Reaction Rate") is True
    assert _meaningful_entity("Temperature") is True
    # Format furniture still dies.
    assert _meaningful_entity("Table 1") is False
    assert _meaningful_entity("42") is False
    assert _meaningful_entity("a | b | c") is False
    memory = ExtractedMemory(entities=[ExtractedEntity(
        ref="e1", entity_type="concept", name="Reaction Rate",
        confidence=0.9, evidence_quote="the reaction rate doubled")])
    assert len(_sanitize_memory(memory).entities) == 1
