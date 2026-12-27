"""ONE hedged-naming predicate (megaloop DK, DISEASES-gates §1).

The disease: a single 0.70 was copied to ~34 sites gating three
different quantities (interpretation = "did we read the words right",
conclusion = interpretation x invented authority/modality multipliers,
existence = log-odds over hand-weighted groups) as if interchangeable.
Cleanly-read S1s died unseen because a 0.83 authority multiplier pushed
their conclusion under a bar meant for the reading, and a measured
0.69 was held while an *unknown* reading named.

The cure: hedged naming ("possible deadline, not confirmed") already
prices uncertainty in its framing. What it must not do is assert a
reading that is probably wrong, launder a conditional/negated source
into a deadline, or name an ungrounded quote. So this predicate takes
exactly those inputs -- title, modality, polarity, grounding, and the
*interpretation* confidence -- and nothing else. Conclusion/authority
multipliers cannot kill a clean reading here because they are not an
input. Unknown interpretation names (the hedge carries it); a measured
reading below the floor holds, because below coin-flip the reading is
more likely wrong than right and even a hedge would mislead.

This predicate is only for hedged, owner-facing naming (brief, digest,
provisional lead). It does NOT decide audience: partition, quarantine,
grant/broadcast, sensitive, suppression, caps, quiet hours, and
ratification walls stay with their owners and must be checked by
callers exactly as before. Stronger actions keep their own bars:
push displacement (which cancels another push) still reads the
stamped conclusion confidence >= 0.70 in stakes_gate --
deliberately not this predicate. (The ask-cap S1 exemption this
docstring once named is gone with the caps, DG; S1 own-card/top
rank now reads the proven reading at this floor.)
"""

from __future__ import annotations

from collections.abc import Iterable

# Below this, the reading is more likely wrong than right. This is the
# only numeric bar hedged naming keeps, and it is on one named quantity
# (interpretation), not on a product of invented multipliers.
READING_FLOOR = 0.50
# Quote grounding is format enforcement (checked upstream at mint):
# when a grounding score is present it must clear the same fuzzy bar
# the reader was held to, or the name is not grounded in the source.
GROUNDING_FLOOR = 0.95

_HELD_MODALITIES = frozenset({"possible", "uncertain", "conditional"})
_HELD_FLAGS = frozenset({
    "conditional", "conditional_obligation", "negated", "negative",
    "negated_obligation", "title_ungrounded", "deadline_unbound",
})


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def naming_hold_reasons(
    *,
    title: str | None,
    modality: str | None = None,
    polarity: str | None = None,
    interpretation_confidence: float | None = None,
    grounded: bool | None = None,
    grounding_score: float | None = None,
    flags: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Why hedged naming must hold, or () when it may name.

    ``interpretation_confidence=None`` means unknown, not weak: it
    names hedged. A measured value under READING_FLOOR holds.
    ``grounded=None`` means grounding was enforced upstream (the
    normal mint path) and is not re-litigated here; an explicit
    ``grounded=False`` or a sub-floor score holds.
    """
    reasons: list[str] = []
    if not str(title or "").strip():
        reasons.append("no_title")
    if str(modality or "").casefold() in _HELD_MODALITIES:
        reasons.append("conditional_or_uncertain_modality")
    if str(polarity or "").casefold() == "negative":
        reasons.append("negated")
    flag_set = {str(flag).casefold() for flag in (flags or [])}
    if flag_set & _HELD_FLAGS:
        reasons.append("conditional_or_negated_flag")
    if grounded is False:
        reasons.append("ungrounded")
    score = _as_float(grounding_score)
    if score is not None and score < GROUNDING_FLOOR:
        reasons.append("ungrounded")
    reading = _as_float(interpretation_confidence)
    if reading is not None and reading < READING_FLOOR:
        reasons.append("weak_reading")
    return tuple(reasons)


def hedged_nameable(**kwargs) -> bool:
    """True iff an unratified obligation may be named, hedged."""
    return not naming_hold_reasons(**kwargs)


def proven_reading_confidence(
    *,
    interpretation_confidence: object = None,
    stamped_conclusion: object = None,
    column_conclusion: object = None,
) -> float | None:
    """The reading confidence a row can *prove*, or None if unknown.

    A known interpretation score governs (weak holds). Otherwise a
    stamped/column *conclusion* at or above the floor is a lower bound
    on the reading (conclusion = interpretation x factors <= 1), so it
    proves the reading clears the floor. A weaker conclusion proves
    nothing either way -- the 0.55 attribution-cap column is not a weak
    reading -- so the reading stays unknown and hedged naming carries
    it, instead of the old 0.69-vs-0.70 cliff excluding it.
    """
    reading = _as_float(interpretation_confidence)
    if reading is not None:
        return reading
    for candidate in (stamped_conclusion, column_conclusion):
        value = _as_float(candidate)
        if value is not None and value >= READING_FLOOR:
            return value
    return None
