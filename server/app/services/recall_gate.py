"""Evidence-threshold gate for recall questions (megaloop AS, redo of AG).

AE made the citation validator reject invented personal facts after the
model phrased them, but sim c5 still showed 2 unanswerable hallucinations
per persona on 4/5 personas: short uncited answers slipped the sentence
checks, same-topic near-miss evidence decorated wrong answers, the
validation/budget fallback dumped hedged excerpts, and voice quoted any
sentence sharing one term. This module gates *before* phrasing, shared by
typed chat and voice ask:

- A recall-shaped question is searched deterministically first. The model
  is only asked to phrase an answer when retrieved evidence supports
  it: every anchor in the question (named person/place, date, number)
  must appear literally in the evidence. DK replaced the >0.5
  salient-term coverage threshold (false-abstained paraphrases whose
  attribute term was reworded: "purchased a pan for cooking" for
  "what did I buy for the kitchen") with a shape rule: attribute
  lookups ("what/when is my X") need every salient term -- a passport
  photo is not a passport number -- while event recall ("what did I
  ...", "where did I ...") needs at least half its terms supported,
  direction-reversal vetoes intact. Near-miss entities/dates still
  abstain instead of borrowing a similar record.
- Below threshold the answer is the canonical abstention plus what was
  searched — byte-identical whether the record is absent, suppressed,
  in another scope, or inside a sealed subject partition, so the wording
  itself leaks nothing about which of those is true. Searched terms come
  only from the owner's own question, never from hidden records.
- Sealed/unknown subject partitions are filtered out of the evidence the
  gate (and the model's search tool) can see, exactly as voice ask
  already required; an open partition the owner operates may answer.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.textnorm import tokens as text_tokens

# One abstention phrasing on every ask surface (AE), now with the search
# that was actually run. The searched terms are the question's own words.
ABSTENTION_PHRASE = "I don't have a record of that"

# Question scaffolding: words that frame a recall question but are not
# part of the fact being recalled ("when did I last see Maya" recalls
# Maya, not "last"/"see"). Keeping them in the denominator would make
# honest evidence fail coverage; keeping them out is what lets a strict
# >half threshold work.
_SCAFFOLD = frozenset("""
the a an and or of to in on at for with from about into over under
what when where who whom whose which why how is are was were do does
did done have has had having can could would should will shall may
i me my mine we our ours you your yours it its that this those these
there here any anything something everything nothing tell tells told
say said says remind remember recall know think last first next
see saw seen meet met meeting talk talked speak spoke get got go
went going come came happen happened please lifelog hey hi hello
much many long often ever still already just really thing things whether among
take took taken being been now involving specifically exactly precisely
ago yesterday today tomorrow recently day days week weeks month months
year years one two three four five six seven eight nine ten eleven
twelve twenty thirty
""".split())  # noqa: SIM905
# FZ: temporal framing ("twenty days ago", "recently") is scaffolding
# like "last": the record's occurred_at carries the when, and keeping
# "twenty/days/ago" in the denominator false-abstained honest evidence
# (battery s-t3 coverage .25 on the exact cancelled record). Weekday/
# month anchors stay literal -- they name which day, not framing.

_WEEKDAYS = frozenset(
    {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"})
_MONTHS = frozenset(
    {"january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"})

# Openers that are requests for action/advice, not recall of a record.
# The gate must not abstain on "how do I…" / "remind me to…" / planning.
_ACTION_RE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+)?(?:"
    r"how (?:do|can|should|would) i|should i|can you|could you|would you|"
    r"remind me to|help me|create|add|schedule|plan|write|draft|make|"
    r"set|delete|cancel|change|update|send|book|buy|give me ideas|"
    r"what should|what can i do|any (?:ideas|suggestions|tips))\b"
    r"|\b(?:next step|work on next|useful next|need to (?:do|bring|finish|prepare)"
    r"|deadlines?|due|overdue|owed|owing|still open)\b"
    # Aggregate/computation shapes are owned by deterministic tools
    # (duration/count), like deadlines: search evidence cannot contain
    # the computed answer, so gating them only false-abstains.
    r"|^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+)?how (?:much|many|long|often)\b",
    re.IGNORECASE,
)
_PERSONAL_RE = re.compile(
    r"\b(?:i|me|my|mine|we|our|ours|myself)\b", re.IGNORECASE)
_QUESTION_SHAPE_RE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+|lifelog[,:]?\s+)*"
    r"(?:what|when|where|who|whom|whose|which|why|how|did|do|does|"
    r"was|were|is|are|have|has|tell me|remind me|show me|list)\b",
    re.IGNORECASE,
)
_PAST_OR_POSSESSIVE_RE = re.compile(
    r"(?:'s\b|\b(?:did|was|were|said|told|went|moved|happened|met|"
    r"expires|expired|starts|started|ends|ended|lives|lived|works|worked)\b)",
    re.IGNORECASE,
)


def salient_terms(question: str) -> list[str]:
    """Content terms of the question, in order, scaffolding removed."""
    terms: list[str] = []
    for token in text_tokens(question):
        if (len(token) < 3 and not token.isdigit()) or token in _SCAFFOLD or token in terms:
            continue
        terms.append(token)
    return terms


def anchor_terms(question: str) -> list[str]:
    """Terms that must literally be in the evidence for it to answer.

    Named entities (capitalized mid-sentence), weekdays/months, and
    numbers/dates are the near-miss surface: evidence about Maya in
    Vancouver does not answer about Maya in Toronto, and a record from
    March does not answer about April. A missing anchor abstains.
    """
    anchors: list[str] = []
    # GP: a capital at the start of ANY sentence is orthography, not
    # a name -- "What is my current project involving coding? Name
    # it specifically." anchored on "name", which no evidence record
    # contains, so every facet probe abstained at the gate however
    # good retrieval was (c37 facet 0/4 every cell). Meta terms
    # (name/current/role/project) name the kind of answer, never
    # the fact, so they are never anchors either.
    for match in re.finditer(r"[^\W_]+(?:[-/][^\W_]+)*", question):
        word = match.group()
        lowered = word.casefold()
        before = question[:match.start()].rstrip()
        # Abbreviations ("Ms. Maya Okafor", "St. Mary") end with a
        # period but do not start a sentence.
        sentence_initial = not before or (
            before[-1] in ".!?"
            and not re.search(r"\b(?:ms|mr|mrs|dr|st|jr|sr)\.$",
                              before, re.IGNORECASE))
        is_name = (
            word[:1].isupper() and len(word) >= 3
            and lowered not in _SCAFFOLD
            and lowered not in _META_TERMS
            and not sentence_initial
        )
        is_date_word = lowered in _WEEKDAYS or (lowered in _MONTHS and lowered != "may")
        is_number = any(char.isdigit() for char in word)
        if (is_name or is_date_word or is_number) and lowered not in anchors:
            anchors.append(lowered)
    return anchors


# FZ: pronoun-free personal shapes. "Where is the passport renewal
# form?" / "What time is the sunrise yoga class?" carry no pronoun
# and no anchor, so they reached the model ungated with near-miss
# hits (battery s-u2/s-u4) -- in a LifeLog chat, location-of-object
# and schedule-time questions are about the owner's records, not
# general knowledge ("where is the capital" is the accepted cost;
# the gate abstains rather than hallucinates, and the wording is
# indistinguishable from absent).
_PERSONAL_SHAPE_RE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+|lifelog[,:]?\s+)*"
    r"(?:where (?:is|are|was|were) (?:the|my|our)\b"
    r"|what (?:time|day|date) is (?:the|my|our)\b)",
    re.IGNORECASE,
)


def is_recall_question(question: str) -> bool:
    """Recall of a personal record, vs advice/action/general chat.

    Conservative: only interrogative/imperative shapes carrying a
    personal reference, or a named anchor with a past/possessive frame
    ("what did Maya say", "when does Maya's passport expire"). Anything
    else keeps the ordinary model path, ungated.
    """
    text = " ".join(str(question or "").split())
    if not text or _ACTION_RE.search(text):
        return False
    if not _QUESTION_SHAPE_RE.search(text):
        return False
    if _PERSONAL_RE.search(text) or _PERSONAL_SHAPE_RE.search(text):
        return bool(salient_terms(text))
    return bool(anchor_terms(text)) and bool(_PAST_OR_POSSESSIVE_RE.search(text))


# BS (C12-8): paraphrase support. BD proved verbatim lookup; AS's lexical
# threshold false-abstained on synonym-only evidence ("dental clinic" for
# "dentist appointment", 10/11 paraphrase cases in the BS pack). Curated
# equivalence classes support salient-term coverage ONLY: anchors (names,
# dates, numbers) stay literal, so near-miss abstention is unchanged, and
# antonyms (buy/sell) are never class-mates. Converses (lend/borrow) are
# separate: they support only when the evidence subject is not the owner
# performing the converse act ("Marcus borrowed my drill" answers "who did
# I lend my drill to"; "I borrowed a drill" does not).
_SYNONYM_CLASSES = (
    frozenset({"dentist", "dental"}),
    frozenset({"appointment", "visit", "booking"}),
    frozenset({"doctor", "physician"}),
    frozenset({"buy", "bought", "purchase", "purchased"}),
    frozenset({"car", "vehicle"}),
    frozenset({"trip", "travel", "vacation", "holiday", "journey"}),
    frozenset({"move", "moved", "relocate", "relocated"}),
    frozenset({"photo", "picture", "image"}),
    frozenset({"email", "emailed", "message", "messaged", "mail", "mailed"}),
    frozenset({"rent", "lease"}),
    frozenset({"salary", "pay", "wage", "wages"}),
    frozenset({"house", "home"}),
    frozenset({"flight", "flew", "fly", "flying"}),
    frozenset({"promise", "promised", "commit", "committed", "agree",
               "agreed", "pledge", "pledged", "assure", "assured"}),
    frozenset({"lend", "lent", "loan", "loaned"}),
    frozenset({"borrow", "borrowed"}),
    frozenset({"send", "sent"}),
    frozenset({"name", "named", "called"}),
    frozenset({"job", "work", "employment"}),
    frozenset({"wedding", "married", "marriage"}),
    frozenset({"park", "parked", "parking"}),
    # FZ battery paraphrase misses (hits=0, gate never saw the record):
    frozenset({"bike", "bicycle"}),
    frozenset({"mom", "mother", "mum", "mama"}),
    frozenset({"dad", "father"}),
    frozenset({"pet", "dog", "cat"}),
    frozenset({"kid", "kids", "child", "children"}),
    frozenset({"flat", "apartment"}),
    frozenset({"address", "street", "home", "house"}),
    frozenset({"service", "serviced", "repair", "tune"}),
    frozenset({"health", "checkup", "vet", "vaccinations"}),
    frozenset({"expire", "expires", "expiry", "renewal", "renew"}),
    frozenset({"join", "joined", "member", "membership"}),
    frozenset({"exercise", "run", "running", "walk", "walks", "gym"}),
)
_CONVERSES = {"lend": "borrow", "lent": "borrow", "loan": "borrow",
              "borrow": "lend", "give": "receive", "send": "receive"}
# "I told Maya I would send…" is a promise with no promise-word in it —
# the BD open question ("what did I promise X?") in its natural record
# shape. First-person future after a speech verb only; "Maya told me she
# would" does not match, so direction is preserved by construction.
_PROMISE_CONSTRUCTION_RE = re.compile(
    r"\b(?:told|said)\b[^.!?]{0,60}\b(?:i would|i'll|i will)\b")


def _stem_match(left: str, right: str) -> bool:
    if left == right:
        return True
    if len(left) >= 6 and len(right) >= 6 and left[:5] == right[:5]:
        return True
    # FZ: inflection prefix (bring/bringing, cancel/cancelled,
    # park/parked). Shorter side >=4 so car/card, rent/rental-as-
    # different-fact stay apart at the 3-letter floor.
    short, long = sorted((left, right), key=len)
    # Inflection suffix only: boat/boathouse and rent/rental are
    # different facts, bring/bringing and cancel/cancelled are not.
    return len(short) >= 4 and long.startswith(short) and \
        long[len(short):] in {"s", "es", "d", "ed", "ing", "er", "est",
                              "ly", "led", "ling", "ment", "ments"}


def _class_members(term: str) -> frozenset[str]:
    for members in _SYNONYM_CLASSES:
        if any(_stem_match(term, member) for member in members):
            return members
    return frozenset()


def expanded_query(question: str) -> str:
    """Retrieval query widened with paraphrase alternates (BS).

    The gate can only judge the retrieved subset; a lexical retriever
    searching "dentist appointment" never surfaces the "dental clinic"
    record for the gate to pass. Alternates are appended, original terms
    kept first, so ranking still prefers verbatim hits.

    FZ: query is salient terms + alternates, not the raw question.
    Raw-question lexical search matched "landlord's" (possessive
    token) against nothing and diluted ranking with scaffolding
    (battery t-d7: the Mr. Chen record never surfaced); on Postgres
    websearch AND-semantics the scaffolding words are worse.
    """
    terms = salient_terms(question)
    if not terms:
        return question
    # GP: meta terms dilute lexical ranking exactly as scaffolding
    # did ("current project involving coding name specifically"
    # ranked generic project/name records beside the label record),
    # so cue terms lead. Meta terms trail as alternates, not
    # deleted: "what project am I demoing?" retrieves on "project"
    # (record says "demo", not "demoing" -- battery s-p8).
    cue = [term for term in terms if term not in _META_TERMS]
    if cue:
        terms = [*cue, *[term for term in terms if term in _META_TERMS]]
    alternates: list[str] = []
    for term in terms:
        for member in sorted(_class_members(term)):
            if member not in alternates and member not in terms and \
                    not _stem_match(term, member):
                alternates.append(member)
        converse = _CONVERSES.get(term)
        if converse and converse not in alternates:
            alternates.append(converse)
    return " ".join([*terms, *alternates[:24]])


def _literal_supported(term: str, corpus_tokens: set[str], corpus_text: str) -> bool:
    if term in corpus_tokens:
        return True
    if not term.isalnum() and term in corpus_text:  # hyphenated date/number
        return True
    # Light stem tolerance (moved/move, appointment/appointments), same
    # rule the AE citation-support check uses for honest paraphrase.
    return any(_stem_match(term, other) for other in corpus_tokens)


def _direction_reversed(term: str, corpus_text: str, anchors: tuple[str, ...]) -> bool:
    """Evidence states the act with the other party as actor (BS).

    "Maya promised me…" / "the landlord emailed me…" must not support
    "what did I promise Maya" / "did I email the landlord": anchor as
    subject of the term (or a class-mate) with the owner as object.
    """
    forms = _class_members(term) | {term}
    verb = "|".join(sorted(re.escape(form) for form in forms))
    # Owner-as-actor anywhere settles direction the right way, even if
    # the other party also acted ("I emailed him; he emailed me back").
    if re.search(rf"\bi\s+(?:{verb})\w*\b", corpus_text):
        return False
    # "<someone> emailed/promised me" with no owner-as-actor statement is
    # the reversed fact, named anchor or not ("the landlord emailed me").
    if re.search(rf"\b(?!i\b)\w+\s+(?:{verb})\w*\s+(?:me|us)\b", corpus_text):
        return True
    for anchor in anchors:
        if re.search(rf"\b{re.escape(anchor)}\b[^.!?]{{0,30}}\b(?:{verb})\w*\b"
                     rf"[^.!?]{{0,20}}\b(?:me|us)\b", corpus_text):
            return True
    return False


def _term_supported(term: str, corpus_tokens: set[str], corpus_text: str,
                    anchors: tuple[str, ...] = ()) -> bool:
    """Salient-term support: literal, synonym class, converse, construction.

    Direction-reversed evidence vetoes support even when the term is
    literally present. Anchors never come through here — they use
    _literal_supported, so a synonym can never stand in for a name/date.
    """
    if _direction_reversed(term, corpus_text, anchors):
        return False
    if _literal_supported(term, corpus_tokens, corpus_text):
        return True
    if any(_literal_supported(member, corpus_tokens, corpus_text)
           for member in _class_members(term)):
        return True
    converse = _CONVERSES.get(term)
    if converse and any(_stem_match(converse, token) for token in corpus_tokens):
        # Owner performing the converse act is the opposite fact.
        if not re.search(rf"\bi\s+(?:{converse}\w*)\b", corpus_text):
            return True
    if term in {"promise", "commit", "agree", "pledge"} and \
            _PROMISE_CONSTRUCTION_RE.search(corpus_text):
        return True
    return False


# Antonym/converse acts that state the opposite fact. Deliberately
# tiny: this is a safety veto, not a synonym class to grow.
_ANTONYMS = {
    "buy": ("sell", "sold"), "bought": ("sell", "sold"),
    "purchase": ("sell", "sold"), "purchased": ("sell", "sold"),
    "sell": ("buy", "bought", "purchase", "purchased"),
    "sold": ("buy", "bought", "purchase", "purchased"),
}


def _opposite_fact(term: str, corpus_text: str,
                   corpus_tokens: set[str]) -> bool:
    # Owner-as-actor of the asked act settles it the right way.
    if any(_stem_match(antonym, token)
           for antonym in _ANTONYMS.get(term, ())
           for token in corpus_tokens) and not re.search(
            rf"\bi\s+(?:{re.escape(term)})\w*\b", corpus_text):
        return True
    converse = _CONVERSES.get(term)
    if converse and re.search(
            rf"\bi\s+(?:{converse}\w*)\b", corpus_text):
        return True
    return False


def sentence_coverage(question: str, sentence: str) -> float:
    """Fraction of the question's salient terms a sentence supports.

    Shared by voice quoting and the cited-quote fallback so a paraphrase
    that clears the gate is not then dropped by a stricter lexical
    sentence check (the AS voice/fallback coverage was literal-only).
    """
    terms = salient_terms(question)
    if not terms:
        return 0.0
    text = sentence.casefold()
    tokens = set(text_tokens(text))
    anchors = tuple(anchor_terms(question))
    matched = sum(1 for term in terms
                  if _term_supported(term, tokens, text, anchors))
    return matched / len(terms)


@dataclass(frozen=True)
class GateDecision:
    passed: bool
    coverage: float
    matched_terms: tuple[str, ...]
    missing_anchors: tuple[str, ...]
    searched_terms: tuple[str, ...]


# Attribute lookup: the answer is a property of a named thing
# ("what is my passport number", "when is my dentist appointment").
# Every salient term must be supported or the evidence is merely
# on-topic. Event recall ("what did I buy...", "where did I park...")
# is answered by a record of the event even when one term was
# paraphrased away, so half support suffices there (DK).
_ATTRIBUTE_LOOKUP_RE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+|lifelog[,:]?\s+)*"
    r"(?:(?:what|when|where|who)\s+(?:is|was|are|were)\s+"
    r"(?:my|our|the)\b"
    # FZ: "what time is the sunrise yoga class" is an attribute of a
    # named thing, not event recall -- half-support passed it on
    # "time"+"class" from unrelated own records (battery s-u2).
    r"|what\s+(?:time|day|date)\s+is\s+(?:the|my|our)\b)",
    re.IGNORECASE,
)
# FZ existence shape: "did I ever buy a boat / join the chess team"
# asks whether the topic fact exists at all; half-support passed it
# on the verb alone (buy->pan, join+team->rowing). All terms required.
_EXISTENCE_RE = re.compile(
    r"\b(?:did|have|has)\s+(?:i|we)\s+ever\b|\bever\s+(?:did|have)\b",
    re.IGNORECASE)
# FZ meta terms name the kind of answer, not the fact: evidence
# "landlord Mr. Chen" answers "landlord's name" without the word
# "name", "Maple Street apartment" answers "current address street"
# without "current". Dropped from the required set only when other
# terms remain; "name" additionally requires a proper-name value in
# evidence (below) so "sister called" cannot answer "sister's name".
# GP: role/project are answer-kind meta like name/current -- the
# evidence record states the label ("Coding Club robot arm build"),
# not the words "project"/"role", so requiring them in an attribute
# lookup false-abstained every structure question. Dropped only
# when a real cue term remains ("what is my current project?"
# still requires project, via the `or terms` fallback).
_META_TERMS = frozenset({"name", "current", "role", "project"})
# FZ value-bearing attributes: topic mention is not the value.
# "Salary review moved" must not pass "what is my salary" (battery
# t-u2/a-u2 gate-passed at coverage 1.0 on the single term). A digit
# in evidence is the deterministic floor for these; phrasing/citation
# checks still apply downstream.
_VALUE_DIGIT_TERMS = frozenset({
    "salary", "number", "age", "price", "cost", "weight", "height",
    "wage", "wages"})
# Capture-date spelling line appended by _evidence_text
# ("Sunday December 2026"): it dates the note, not the event.
_DATE_SPELLING_LINE_RE = re.compile(
    r"^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday) "
    r"(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december) \d{4}$")
_PAST_EVENT_RE = re.compile(
    r"\b(?:did|was|were|happened|went|took|finished|completed)\b",
    re.IGNORECASE)


def assess_evidence(question: str, evidence_texts: list[str]) -> GateDecision:
    """Judge retrieved evidence against the question, pre-phrasing.

    Pass requires: at least one evidence text, every anchor literally
    supported, and term support by question shape (DK): attribute
    lookups need all salient terms; event recall needs at least half
    (and at least one). Support is over the union of evidence, so an
    answer assembled from two records still passes; anchors and
    direction-reversal vetoes are unchanged, as is the canonical
    abstention wording.
    """
    terms = salient_terms(question)
    anchors = anchor_terms(question)
    corpus_text = "\n".join(text for text in evidence_texts if text).casefold()
    corpus_tokens = set(text_tokens(corpus_text))
    matched = tuple(
        term for term in terms
        if _term_supported(term, corpus_tokens, corpus_text, tuple(anchors)))
    # FZ: weekday/month anchors name the event's day. The capture-date
    # spelling line ("Sunday December 2026") dates the note, so it
    # cannot satisfy "appointment in December" for an April booking
    # captured in December (battery t-u4/s-u8/a-u8). Past-event
    # questions ("what did I do in March") keep it: there the record
    # date is the event date. Name/number anchors are unaffected.
    anchor_text = corpus_text
    anchor_tokens = corpus_tokens
    if not _PAST_EVENT_RE.search(question or ""):
        kept = [line for line in corpus_text.splitlines()
                if not _DATE_SPELLING_LINE_RE.match(line.strip())]
        anchor_text = "\n".join(kept)
        anchor_tokens = set(text_tokens(anchor_text))
    # Anchors stay literal (BS): synonyms widen salient coverage, never
    # stand in for the named person/place/date the question asks about.
    missing_anchors = tuple(
        anchor for anchor in anchors
        if not _literal_supported(
            anchor,
            anchor_tokens if anchor in _WEEKDAYS or anchor in _MONTHS
            else corpus_tokens,
            anchor_text if anchor in _WEEKDAYS or anchor in _MONTHS
            else corpus_text))
    coverage = len(matched) / len(terms) if terms else 0.0
    # FZ required set: meta terms dropped when real terms remain.
    required = [term for term in terms if term not in _META_TERMS] or terms
    required_matched = [term for term in required if term in matched]
    # Direction-reversed / opposite-fact evidence is not merely
    # unsupported: "Maya promised me" must veto "what did I promise
    # Maya", "I borrowed a drill" must veto "who did I lend my drill
    # to", and "sold the pan" must veto "what did I buy" -- DK
    # half-support would otherwise pass each on the topic term alone.
    reversed_terms = tuple(
        term for term in terms
        if _direction_reversed(term, corpus_text, tuple(anchors))
        or _opposite_fact(term, corpus_text, corpus_tokens))
    if reversed_terms:
        support_ok = False
    elif _ATTRIBUTE_LOOKUP_RE.search(question or "") or \
            _EXISTENCE_RE.search(question or ""):
        support_ok = bool(required) and \
            len(required_matched) == len(required)
    else:
        support_ok = bool(required_matched) and \
            len(required_matched) / len(required) >= 0.5
    # FZ anchor co-occurrence: union support let "Robin" (picnic
    # record) + "budget" (Maya record) pass "what did Robin say
    # about the budget" at coverage 1.0. When a name anchor exists,
    # one anchor-bearing record must support >half the required
    # terms; multi-record answers still pass when the anchor record
    # carries the topic (BS promise/budget union: Maya record 2/3).
    if support_ok and anchors and len(required) > 1:
        name_anchors = [a for a in anchors
                        if a not in _WEEKDAYS and a not in _MONTHS
                        and not any(c.isdigit() for c in a)]
        if name_anchors:
            best = 0.0
            for text in evidence_texts:
                lowered = (text or "").casefold()
                tokens = set(text_tokens(lowered))
                if not any(_literal_supported(a, tokens, lowered)
                           for a in name_anchors):
                    continue
                hits = sum(
                    1 for term in required
                    if _term_supported(term, tokens, lowered,
                                       tuple(anchors)))
                best = max(best, hits / len(required))
            support_ok = best > 0.5
    # FZ value floors (see _VALUE_DIGIT_TERMS / _META_TERMS).
    if support_ok and any(term in _VALUE_DIGIT_TERMS for term in terms):
        # Digit must sit in a record supporting the value term, and
        # capture dates (ISO / spelled) never count as the value.
        support_ok = False
        for text in evidence_texts:
            cleaned = re.sub(r"\d{4}-\d{2}-\d{2}[^\n]*", " ",
                             (text or "").casefold())
            cleaned = "\n".join(
                line for line in cleaned.splitlines()
                if not _DATE_SPELLING_LINE_RE.match(line.strip()))
            tokens = set(text_tokens(cleaned))
            if any(_term_supported(term, tokens, cleaned,
                                   tuple(anchors))
                   for term in terms if term in _VALUE_DIGIT_TERMS) \
                    and any(char.isdigit() for char in cleaned):
                support_ok = True
                break
    # GP: the proper-name floor is for name-as-value ("landlord's
    # name"), not the imperative verb ("Name it specifically") --
    # the latter demanded a proper name in evidence for every
    # facet question, on top of the anchor bug above.
    if support_ok and re.search(
            r"(?:'s|of|is)\s+name\b|^\s*what\s+name\b",
            question or "", re.IGNORECASE):
        question_words = {word.casefold() for word in
                          re.findall(r"[^\W_]+", question or "")}
        proper = False
        for text in evidence_texts:
            for sentence in (text or "").splitlines():
                words = re.findall(r"[^\W_]+", sentence)
                for word in words[1:]:  # skip sentence-initial cap
                    if word[:1].isupper() and len(word) >= 3 and \
                            word.casefold() not in question_words and \
                            word.casefold() not in _SCAFFOLD:
                        proper = True
        support_ok = proper
    passed = bool(
        terms and corpus_text and not missing_anchors and support_ok
    )
    return GateDecision(
        passed=passed, coverage=coverage, matched_terms=matched,
        missing_anchors=missing_anchors, searched_terms=tuple(terms),
    )


def canonical_abstention(question: str) -> str:
    """The abstention, identical for absent/suppressed/sealed/out-of-scope.

    Names only what was searched (the question's own salient terms) and
    the scope in generic words. It never says records exist but are
    hidden, never counts hidden matches, and never names a partition —
    any of those would turn abstention into an oracle for sealed content.
    """
    # What was searched is named as a corpus, never by echoing the
    # question's terms back: voice is a broadcast medium, and echoing
    # a sealed partition's name aloud would leak through the wording.
    return (
        f"{ABSTENTION_PHRASE}. I searched your saved records in this "
        "scope and nothing there answers this. "
        "If you capture it, I'll remember it for next time."
    )


async def partition_visible(
    session: AsyncSession, owner_user_id: uuid.UUID,
    source_type: str, source_id: str | uuid.UUID,
) -> bool:
    """Sealed/unknown subject partitions stay out of recall evidence.

    AS x AY: derived types (claims/readings/open-loops) are now
    subject-tagged (AY migration 059), so a provably-self derived row
    stays visible while a proxy partition exists, a sealed partition's
    row stays hidden, and unknown-lineage rows fail closed while any
    wall holds content. Untagged types (summaries) still fail closed
    while any wall holds content. Shared by voice ask, the chat
    pre-model gate, and the model's search tool so no ask surface can
    quote what another must not speak.
    """
    from app.models.captures import Capture
    from app.models.claims import MemoryClaim
    from app.models.files import Commitment
    from app.models.ingest import Event
    from app.models.intelligence import MemoryReading
    from app.models.open_loops import OpenLoop
    from app.services.subjects import get_subject, subject_is_open, walls_active

    model = {"capture": Capture, "event": Event,
             "commitment": Commitment, "memory_claim": MemoryClaim,
             "memory_reading": MemoryReading,
             "open_loop": OpenLoop}.get(source_type)
    if model is None:
        return not await walls_active(session, owner_user_id)
    try:
        row_id = uuid.UUID(str(source_id))
    except ValueError:
        return False
    row = await session.get(model, row_id)
    if row is None:
        return False
    # AZ x AY: shared-device quarantine sets actor_kind=unknown/other
    # while subject_kind may still read "self"; unknown attribution is
    # never recall evidence, and other-actor rows need an open
    # partition to be spoken.
    # BS x BN: a paraphrase that clears the gate must not quote an
    # uncertain extraction's candidate date as fact. Uncertain rows are
    # cards for the user to resolve, not recall evidence.
    row_data = getattr(row, "data", None) or {}
    if isinstance(row_data, dict) and (
            row_data.get("extraction_uncertain")
            or row_data.get("reader_status") == "uncertain"):
        return False
    # ET (c31): held/quarantined/not-mine rows are never recall
    # evidence. A held commitment carries no actor_kind/subject_kind
    # columns, so it read as owner/self here and the day-7 due-date
    # answer named Robin's obligation after attribution_not_mine.
    # Flags, a quarantined linked capture, or a title naming the
    # pending/decided-other person all close this door; the
    # abstention stays indistinguishable from absent.
    if isinstance(row_data, dict) and (
            row_data.get("quarantined")
            or row_data.get("attribution_pending")
            or row_data.get("attribution_decision") == "not_mine"):
        return False
    if source_type == "commitment":
        from app.services.shared_device import commitment_link_quarantined

        if await commitment_link_quarantined(
                session, owner_user_id, row_data,
                getattr(row, "mapping_key", None),
                title=getattr(row, "title", None)):
            return False
    elif source_type in {"memory_claim", "memory_reading", "open_loop"} \
            and getattr(row, "subject_id", None) is None \
            and isinstance(row_data, dict) \
            and not (row_data.get("user_confirmed")
                     or row_data.get("confirmed_via")
                     or row_data.get("explicit_owner_confirmation")):
        # Derived rows from a held capture retag subject unknown;
        # wall-free unknown lineage otherwise reads as speakable.
        # A statement/title naming the pending or decided-other
        # person is held content, whatever the lineage tag says.
        from app.services.shared_device import (
            decided_other_labels,
            pending_attribution_labels,
            text_names_label,
        )

        texts = [str(row_data.get(key) or "")
                 for key in ("statement", "title", "quote")]
        texts.append(str(getattr(row, "title", "") or ""))
        labels = (
            await pending_attribution_labels(session, owner_user_id)
            + await decided_other_labels(session, owner_user_id))
        if any(text_names_label(text, label)
               for text in texts for label in labels):
            return False
    actor = getattr(row, "actor_kind", "owner")
    if actor == "unknown":
        return False
    if actor == "other" and row.subject_id is None:
        return False
    if row.subject_id is not None:
        subject = await get_subject(session, owner_user_id, row.subject_id)
        return subject is not None and subject_is_open(subject)
    kind = getattr(row, "subject_kind", "self")
    if kind == "self":
        return True
    # other-without-partition / unknown lineage: quarantined while
    # any wall exists to leak across; speakable only wall-free.
    return not await walls_active(session, owner_user_id)
