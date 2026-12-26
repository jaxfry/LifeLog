"""One Unicode text-normalization vocabulary for identity and grounding.

Anti-hardcode audit B1/B3/B7/B8: canonical keys were ``[a-z0-9]+`` in 16
places, so accented names fragmented (``février`` -> ``f vrier``) and
CJK/Arabic/Cyrillic names tokenized to the empty string — entity keys
collided or vanished, and grounding/dedupe/coverage inherited it. Every
identity, slug, and grounding tokenizer now goes through here.

Tokens are NFC + casefold + Unicode alphanumeric runs (``[^\\W_]+``):
underscore and punctuation separate, letters in any script survive. A
spaceless CJK name stays one token instead of disappearing. ASCII input
produces exactly the old ``[a-z0-9]+`` tokens, so existing ASCII
canonical keys and slugs are unchanged; ``legacy_ascii_*`` exists only
so lookups can still find rows written before this change.
"""

import re
import unicodedata

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_LEGACY_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokens(text: str | None) -> list[str]:
    """Unicode alphanumeric tokens, NFC-normalized and casefolded."""
    if not text:
        return []
    return _TOKEN_RE.findall(unicodedata.normalize("NFC", text).casefold())


def canonical_key(text: str | None) -> str:
    """Separator-insensitive identity key: 'VS-Code' == 'vs code'."""
    return " ".join(tokens(text))


def legacy_ascii_key(text: str | None) -> str:
    """Pre-Unicode ``[a-z0-9]+`` key, for read-fallback lookups only.

    Never write this for new rows. An empty legacy key (pure non-ASCII
    name) must never be used as a lookup key: it matched everything.
    """
    return " ".join(_LEGACY_TOKEN_RE.findall((text or "").casefold()))


def slugify(text: str | None, *, separator: str = "-") -> str:
    """Unicode slug: 'Santé mentale' -> 'santé-mentale', not 'sant'."""
    return separator.join(tokens(text))


def legacy_ascii_slug(text: str | None, *, separator: str = "-") -> str:
    return separator.join(_LEGACY_TOKEN_RE.findall((text or "").casefold()))


def slug_variants(text: str | None, *, separator: str = "-") -> list[str]:
    """[current slug, legacy slug if different] for duplicate checks."""
    current = slugify(text, separator=separator)
    legacy = legacy_ascii_slug(text, separator=separator)
    variants = [current] if current else []
    if legacy and legacy != current:
        variants.append(legacy)
    return variants


# Date/function words that are evidence of *when*, not title content.
# English + French (immersion boards are a supported input; the date
# parser already speaks both). One copy: inbox grounding and abstention
# line-coverage previously hand-rolled divergent subsets (audit B7).
DATE_STOPWORDS = frozenset({
    "due", "by", "on", "at", "the", "a", "an", "for", "to", "of", "in",
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december", "jan", "feb",
    "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "mon", "tue", "tues", "wed", "thu", "thur", "thurs", "fri",
    "sat", "sun", "tomorrow", "tmrw", "today", "tonight", "am", "pm", "eod",
    # French date words are date evidence, not title content.
    "janvier", "janv", "février", "fevrier", "févr", "fevr", "mars",
    "avril", "avr", "mai", "juin", "juillet", "juil", "août", "aout",
    "septembre", "octobre", "novembre", "décembre", "decembre", "déc",
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi",
    "dimanche", "demain", "le", "la",
})

# Board shorthand expansions. Per-school vocabulary in principle (audit
# B8: learn aliases from ratified corrections eventually); one shared
# copy until then, instead of the two divergent maps inbox/abstention
# each maintained.
ABBREVIATION_EXPANSIONS = {
    "hwk": "homework", "rpt": "report", "phys": "physics",
    "chem": "chemistry", "bio": "biology", "calc": "calculus",
    "eng": "english", "q": "question",
}
ABBREVIATIONS = {
    **ABBREVIATION_EXPANSIONS,
    **{full: short for short, full in ABBREVIATION_EXPANSIONS.items()},
}
