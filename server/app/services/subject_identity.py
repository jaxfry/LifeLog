"""Cross-detector subject identity (FG, aged c32).

One subject, many detector identities: the model layer cards
"Basket weaving society", the project detector later proposes
"Basket Weaving"; the user ratifies "Weekly pottery class at Kiln
House", the detector mints a "Pottery Class" twin. Exact-label and
seed-feature identity cannot see these as one subject, so ratified
rows never decayed and rejections never transferred.

Subject identity here is deliberately narrow: normalized content
tokens (generic org/cadence/filler words dropped), and a match only
when the smaller token set is contained in the larger, carries at
least two tokens, and covers at least half of the larger set.
Similarity below that bar generates merge proposals elsewhere; it
never merges, suppresses, or retires anything here.
"""

from __future__ import annotations

import re

_GENERIC_TOKENS = frozenset({
    # filler / cadence / generic org shape: not identity-bearing
    "the", "a", "an", "at", "in", "on", "of", "for", "to", "by",
    "weekly", "daily", "monthly", "society", "association", "group",
    "organisation", "organization", "update", "reminder", "please",
    "this", "that", "your", "you", "is", "are", "was", "were",
})


def subject_tokens(label: object) -> frozenset[str]:
    """Identity-bearing tokens of a label/title (dates/numbers out)."""
    return frozenset(
        token for token in re.split(
            r"[^a-z0-9]+", str(label or "").casefold())
        if token and not token.isdigit() and token not in _GENERIC_TOKENS
    )


def subject_match(a: object, b: object) -> bool:
    """Same subject under restatement, per the narrow rule above."""
    tokens_a, tokens_b = subject_tokens(a), subject_tokens(b)
    if not tokens_a or not tokens_b:
        return False
    if tokens_a == tokens_b:
        return len(tokens_a) >= 2 or max(
            len(t) for t in tokens_a) >= 5
    smaller, larger = sorted((tokens_a, tokens_b), key=len)
    return (
        len(smaller) >= 2
        and smaller <= larger
        and len(smaller) / len(larger) >= 0.5
    )
