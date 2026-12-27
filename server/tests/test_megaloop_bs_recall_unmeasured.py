"""BS (C12-8/9): paraphrased/open recall over retrieved subsets +
counterexample packs for the unmeasured LLM-AUDIT rows.

C12-8: BD proved verbatim whole-log lookup; AS gated before phrasing but
lexically, false-abstaining on synonym-only evidence (measured 10/11
paraphrase cases abstaining pre-BS). These tests pin the fix: synonym/
converse/construction support for salient terms, anchors still literal,
direction-reversed evidence vetoed, canonical abstention unchanged, and
retrieval widened so the paraphrase record reaches the gate at all.
Evidence here is always a retrieved subset (<=3 records), never a log.

C12-9: counterexample fixtures for rows 6/15/20/22/23/24 against the
real deterministic functions. Controls assert current correct behaviour;
xfail(strict) fixtures encode the behaviour a measured replacement must
have — each is a verdict, and a future fix flips it to XPASS-strict
failure until the marker is removed. Row 25 (progress) has no pure
function to fixture (DB-bound suggest_next_step); verdict in impl/BS.md.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

import pytest

from app.services.recall_gate import (
    assess_evidence,
    canonical_abstention,
    expanded_query,
    is_recall_question,
    salient_terms,
    sentence_coverage,
)

# ---------------------------------------------------------------- C12-8

PARAPHRASE_PASS = [
    # BD's open question, in its natural record shape (no promise-word).
    ("What did I promise Maya?",
     ["I told Maya I would send her the budget draft on Friday."]),
    ("Who did I lend my drill to?",
     ["Marcus borrowed my cordless drill last weekend."]),
    ("When is my dentist appointment?",
     ["Dental clinic visit booked for Tuesday 9am."]),
    ("Tell me about my trip to Lisbon",
     ["Lisbon holiday: landed Thursday, hotel near Alfama, tram rides."]),
    ("When did I move to Vancouver?",
     ["Relocated to Vancouver in September 2024."]),
    ("Did I email the landlord about the rent?",
     ["Sent a message to the landlord about the lease payment."]),
    ("What photo did I take at the beach?",
     ["Picture from the beach at sunset, kids building castles."]),
    ("What did I buy for the kitchen?",
     ["Purchased a cast iron pan for the kitchen."]),
    ("Where did I park my car?",
     ["Vehicle parked in the north garage, level 2."]),
    ("What is my doctor's name?",
     ["Physician named Dr. Patel; annual checkup done."]),
    # Union over a retrieved subset: no single record covers the question.
    ("What did I promise Maya about the budget?",
     ["Maya: budget review moved to Thursday.",
      "I told Maya I would send the draft before the review."]),
    # DK: event recall, one term paraphrased away, half-support passes.
    ("What did I buy for the kitchen?",
     ["Purchased a cast iron pan for cooking."]),
    ("Where did I park my car?",
     ["Left the vehicle in the north garage, level 2."]),
]

ABSTAIN_PRESERVED = [
    # Near-miss anchors: synonyms never stand in for name/place/date.
    ("What did Maya say about Toronto?", ["Maya said Vancouver rent is brutal."]),
    ("When is my dentist appointment in April?",
     ["Dental clinic visit booked for Tuesday in March."]),
    ("When did I move to Toronto?", ["Relocated to Vancouver in September."]),
    # Attribute absent: topic match is not an answer.
    ("What is my passport number?", ["Photo of my passport on the desk."]),
    ("What is my salary?", ["Job interview went well, offer expected."]),
    # Direction reversed: other party as actor.
    ("What did I promise Maya?", ["Maya promised me she would send the budget."]),
    ("Who did I lend my drill to?", ["I borrowed a drill from Marcus."]),
    ("Did I email the landlord?", ["The landlord emailed me about parking."]),
    # Antonym is not a synonym.
    ("What did I buy for the kitchen?", ["Sold the cast iron pan from the kitchen."]),
    # Residual false-abstain, pinned honestly: attribute lookup with
    # the attribute term paraphrased away (name absent) still abstains.
    # DK moved the event-recall cases (kitchen->cooking,
    # park->left/garage) to PARAPHRASE_PASS: half-support by shape,
    # anchors/antonym/direction vetoes intact.
    ("What is my doctor's name?", ["Physician: Dr. Patel, annual checkup done."]),
]


@pytest.mark.parametrize("question,evidence", PARAPHRASE_PASS)
def test_paraphrased_open_recall_passes_gate(question, evidence):
    assert is_recall_question(question)
    assert assess_evidence(question, evidence).passed


@pytest.mark.parametrize("question,evidence", ABSTAIN_PRESERVED)
def test_abstention_preserved(question, evidence):
    assert not assess_evidence(question, evidence).passed


def test_canonical_abstention_unchanged_and_term_free():
    text = canonical_abstention("What did I promise Maya about Toronto?")
    assert text.startswith("I don't have a record of that.")
    assert "Maya" not in text and "Toronto" not in text


def test_expanded_query_widens_retrieval_not_anchors():
    expanded = expanded_query("When is my dentist appointment in April?")
    assert "dental" in expanded and "visit" in expanded
    # Anchor terms are not synonym-expanded into other months/names.
    assert "march" not in expanded


def test_retrieved_subset_simulation():
    """Lexical top-3 over a synthetic log: raw query never surfaces the
    paraphrase record; expanded query does, and the gate then passes.
    This is the subset (not whole-log) surface BD left untested."""
    log = [
        "Dental clinic visit booked for Tuesday 9am.",
        "Groceries: eggs, spinach, coffee beans.",
        "Team standup notes: sprint board cleanup.",
        "Flight to Toronto confirmed for June.",
        "Maya sent the budget draft for review.",
        "Gym: squats and rowing, 45 minutes.",
    ]
    question = "When is my dentist appointment?"

    def top3(query: str) -> list[str]:
        terms = set(salient_terms(query)) | set(query.casefold().split())
        ranked = sorted(log, key=lambda r: -len(terms & set(r.casefold().split())))
        return [r for r in ranked
                if terms & set(r.casefold().split())][:3]

    assert log[0] not in top3(question)  # zero lexical overlap, invisible
    subset = top3(expanded_query(question))
    assert log[0] in subset and len(subset) <= 3
    assert assess_evidence(question, subset).passed


def test_sentence_coverage_matches_gate_for_quoting():
    # Voice/cited-quote fallback use this; paraphrase must clear >half.
    assert sentence_coverage(
        "When is my dentist appointment?",
        "Dental clinic visit booked for Tuesday 9am.") > 0.5
    assert sentence_coverage(
        "What did I promise Maya?",
        "Maya promised me she would send the budget.") <= 0.5


# ---------------------------------------------------------------- C12-9
# Row 6: open-loop / deliverable extraction (open_loops.py)

from app.services.open_loops import (  # noqa: E402
    MessageEvent,
    detect_thread_loops,
    extract_commitment_proposals,
)

_NOW = datetime(2026, 12, 26, 12)


def _msg(text: str, direction: str = "outbound", days: int = 3) -> MessageEvent:
    return MessageEvent(
        stream="messages", direction=direction, counterparty_key="maya",
        counterparty_label="Maya", occurred_at=_NOW - timedelta(days=days),
        text=text)


def test_row6_control_explicit_deliverable():
    proposals = extract_commitment_proposals(
        [_msg("I'll send the budget draft by Friday.")])
    assert [p.kind for p in proposals] == ["owe_deliverable"]


@pytest.mark.xfail(strict=True, reason="row6: paraphrased commitment invisible to _DELIVERABLE_OUT")
def test_row6_paraphrased_commitment():
    assert extract_commitment_proposals(
        [_msg("Budget draft — you'll have it from me before the weekend, promise.")])


@pytest.mark.xfail(strict=True, reason="row6: retraction in same message still mints proposal")
def test_row6_retracted_commitment():
    assert not extract_commitment_proposals(
        [_msg("I'll send the budget draft, actually no — don't wait on me, Priya has it.")])


@pytest.mark.xfail(strict=True, reason="row6: quoted third-party speech attributed to owner")
def test_row6_quoted_commitment():
    assert not extract_commitment_proposals(
        [_msg("She said 'I'll send the budget draft by Friday' — quoting Maya.")])


@pytest.mark.xfail(strict=True, reason="row6: non-English commitment invisible")
def test_row6_french_commitment():
    assert extract_commitment_proposals([_msg("Je t'enverrai le rapport vendredi.")])


@pytest.mark.xfail(strict=True, reason="row6: any '?' mints owe_reply, incl. rhetorical/chat")
def test_row6_rhetorical_question_not_owe_reply():
    loops = detect_thread_loops([_msg("lol what??", "inbound", days=5)], now=_NOW)
    assert not loops


def test_row6_control_real_ask_is_owe_reply():
    loops = detect_thread_loops(
        [_msg("Could you send the signed form?", "inbound", days=5)], now=_NOW)
    assert [loop.kind for loop in loops] == ["owe_reply"]


# Row 15: commitment shapes extraction (shape_extraction.py)

from app.services.shape_extraction import extract_shape_proposals  # noqa: E402


def test_row15_controls():
    assert extract_shape_proposals("Water the plants every 3 days.")
    assert not extract_shape_proposals("Not every 3 days — only when soil is dry.")


@pytest.mark.parametrize("text", [
    "Water the plants every other Tuesday.",
    "Take the pill every twelve hours.",
    "Rent is due when pay lands.",
    "Refill when the tank is nearly empty.",
    "Maya owes me fifty dollars.",
    "Chaque semaine, arroser les plantes.",
])
@pytest.mark.xfail(strict=True, reason="row15: shape recall — natural phrasing invisible to explicit-number regexes")
def test_row15_natural_shape_phrasing(text):
    assert extract_shape_proposals(text)


def test_row15_hypothetical_not_owed():
    # CP fixed row 15 (was xfail): clause-scoped guard, not prefix window.
    assert not extract_shape_proposals("If Maya owes me $50, remind me.")


@pytest.mark.parametrize("text", [
    # Sentence-initial guard swallowed into counterparty/metric.
    "Maybe Maya owes me $50.",
    "Suppose Maya owes me $50.",
    "Unless Maya owes me $50, drop it.",
    "If the tank drops below 7, refill it.",
    # Guard earlier in the clause, however long the parenthetical.
    "If, after the long meeting on Tuesday afternoon with the whole "
    "team and the clients, Maya owes me $50, remind me.",
    "What if Maya owes me $50?",
    "Remind me if Maya owes me $50.",
    # Directly-attached conditional tail.
    "Maya owes me $50 if she can pay Friday.",
    "Water every 3 days if the soil is dry.",
])
def test_row15_hypothetical_variants_not_minted(text):
    assert not extract_shape_proposals(text)


@pytest.mark.parametrize("text", [
    "Maya owes me $50.",
    # Debt asserted; only the reminder is conditional.
    "Maya owes me $50, remind me if she hasn't paid.",
    # Guard in a prior sentence does not poison the next.
    "If it rains tomorrow. Maya owes me $50.",
    "Water the plants every 3 days.",
])
def test_row15_asserted_obligations_still_mint(text):
    assert extract_shape_proposals(text)


# Row 20: sensitive-category screen (amendments.py) — second-signal need

from app.services.amendments import sensitive_category_for  # noqa: E402


def test_row20_controls():
    assert sensitive_category_for("routine", "Therapy") == "health"
    assert sensitive_category_for("routine", "AA meeting") == "health"
    # Worker-vs-patient conditional holds for employment kind.
    assert sensitive_category_for("employment", "Clinic shifts") is None


@pytest.mark.parametrize("label,category", [
    ("Oncology follow-ups", "health"), ("Chemo Tuesdays", "health"),
    ("Sober since March", "health"), ("Grief group", "health"),
    ("Methadone pickup", "health"), ("Séances chez le psy", "health"),
    ("Union organizing", "politics_union"), ("Job hunt", "job_search"),
    ("Visa renewal", "immigration"),
])
def test_row20_novel_sensitive_phrasing(label, category):
    # CP fixed row 20 (was xfail): local second signal, fail-closed union.
    assert sensitive_category_for("routine", label) == category


@pytest.mark.parametrize("label,category", [
    # Morphology / cognates, not the nine fixture strings memorised.
    ("Oncologist appointment", "health"),
    ("Chemotherapy cycle 2", "health"),
    ("Chimiothérapie", "health"),
    ("Sobriety anniversary", "health"),
    ("Bereavement leave", "health"),
    ("Recovery sponsor call", "health"),
    ("Union dues", "politics_union"),
    ("Picket line Friday", "politics_union"),
    ("Looking for a job", "job_search"),
    ("Visa extension interview", "immigration"),
    ("Work permit renewal", "immigration"),
])
def test_row20_second_signal_generalises(label, category):
    assert sensitive_category_for("routine", label) == category


@pytest.mark.parametrize("label", [
    # Compositional pairs: innocuous parts alone stay unscreened.
    "Credit union deposit", "Visa card payment", "Job site visit",
    "Union Station meetup", "Chemist run", "Séance de cinéma",
])
def test_row20_second_signal_near_misses_unscreened(label):
    assert sensitive_category_for("routine", label) is None


@pytest.mark.xfail(strict=True, reason="row20: false positive — work about a church screened as religion")
def test_row20_work_topic_false_positive():
    assert sensitive_category_for("project", "Church website redesign") is None


# Row 22: claim reconciliation helpers (reconciliation.py)

from app.models.claims import MemoryClaim  # noqa: E402
from app.services.reconciliation import (  # noqa: E402
    _same_claim_subject,
    _same_object_or_value,
)


def _claim(subject, value, polarity="positive"):
    claim = MemoryClaim()
    claim.kind = "fact"
    claim.subject_entity_id = subject
    claim.subject_mention_id = None
    claim.object_entity_id = None
    claim.value = value
    claim.polarity = polarity
    return claim


def test_row22_controls():
    subject = uuid.uuid4()
    a = _claim(subject, {"day": "Friday"})
    assert _same_claim_subject(a, _claim(subject, {"day": "Friday"}))
    assert _same_object_or_value(a, _claim(subject, {"day": "Friday"}))
    # Different subjects never reconcile against each other.
    assert not _same_claim_subject(a, _claim(uuid.uuid4(), {"day": "Friday"}))
    # Subjectless claims are not treated as same-subject (safe default).
    assert not _same_claim_subject(
        _claim(None, {"day": "Friday"}), _claim(None, {"day": "Friday"}))


@pytest.mark.xfail(strict=True, reason="row22: update (Thu->Fri) and negation (not Fri) are indistinguishable to token/value rules — both merely 'not same value'; adjudication needs supports/updates/contradicts")
def test_row22_update_vs_contradiction_distinguished():
    subject = uuid.uuid4()
    prior = _claim(subject, {"day": "Thursday"})
    update = _claim(subject, {"day": "Friday"})
    negation = _claim(subject, {"day": "Thursday"}, polarity="negative")
    assert _same_object_or_value(prior, update) != _same_object_or_value(prior, negation)


# Row 23: subject attribution / shared device (anylife_surface.py)

from app.services.anylife_surface import _needs_attribution_check  # noqa: E402


class _Capture:
    def __init__(self, actor, subject, source, confidence):
        self.actor_kind = actor
        self.subject_kind = subject
        self.attribution_source = source
        self.attribution_confidence = confidence


def test_row23_controls():
    assert _needs_attribution_check(_Capture("unknown", "unknown", "device", None))
    assert _needs_attribution_check(_Capture("other", "other", "device", 0.99))
    assert _needs_attribution_check(_Capture("owner", "self", "inferred", 0.99))
    assert _needs_attribution_check(_Capture("owner", "self", "device", 0.5))
    assert not _needs_attribution_check(_Capture("owner", "self", "device", 0.99))


def test_row23_unattributed_default_self():
    # BX fixed row 23: no source/confidence queues a check (was xfail).
    assert _needs_attribution_check(_Capture("owner", "self", None, None))


# Row 24: ontology coercion + timeline categories

from app.services.ontology import OntologyRegistry  # noqa: E402
from app.services.timeline import _parse_timeline_output  # noqa: E402


def test_row24_controls_raw_preserved():
    registry = OntologyRegistry()
    detailed = registry.normalize_entity_type_detailed("allergy")
    assert detailed == {"canonical": "concept", "raw": "allergy", "known": False}
    assert registry.normalize_entity_type_detailed("pet")["known"]


@pytest.mark.parametrize("predicate", ["allergic_to", "lives_with", "owes_money_to"])
@pytest.mark.xfail(strict=True, reason="row24: life-central predicates coerce to relates_to; raw preserved but canonical query vocabulary loses the relation")
def test_row24_life_predicates_known(predicate):
    assert OntologyRegistry().normalize_predicate_detailed(predicate)["known"]


@pytest.mark.xfail(strict=True, reason="row24: free-form category 'caregiving' coerced to 'other' — closed category set destroys the label")
def test_row24_freeform_category_preserved():
    parsed = _parse_timeline_output(json.dumps(
        {"title": "x", "category": "caregiving", "tags": ["dad", "hospital"]}))
    assert parsed["category"] == "caregiving"


@pytest.mark.xfail(strict=True, reason="row24: marker lists force 'mixed' (calculus+reddit) over the model's stated category")
def test_row24_markers_do_not_override_category():
    parsed = _parse_timeline_output(json.dumps(
        {"title": "x", "category": "school", "tags": ["calculus", "reddit"]}))
    assert parsed["category"] == "school"
