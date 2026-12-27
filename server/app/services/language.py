"""Per-person language rendering for system-generated brief/card text.

One knob per person (``PlanningProfile.data["language"]``: ``"en"`` or
``"fr"``, set via ``PUT /planning/language``), not a locale maze. Only
text LifeLog itself generates is rendered in that language — the owner's
own titles, quotes and captures are never translated, paraphrased or
rewritten. Unsupported/absent values fall back to English and say so via
the resolution source, so a client can tell "chose English" from
"never chose".
"""

from __future__ import annotations

from typing import Any

SUPPORTED_LANGUAGES = ("en", "fr")
DEFAULT_LANGUAGE = "en"


def normalize_language(value: object) -> str | None:
    """``fr-CA``/``fr_FR``/``Français`` -> ``fr``; unsupported -> None."""
    if not isinstance(value, str):
        return None
    text = value.strip().casefold().replace("_", "-")
    if not text:
        return None
    primary = text.split("-")[0]
    if primary in SUPPORTED_LANGUAGES:
        return primary
    if text.startswith(("français", "francais", "french")):
        return "fr"
    if text.startswith("english"):
        return "en"
    return None


def resolve_language(
    profile_data: dict | None, *, explicit: object = None,
) -> tuple[str, str]:
    """(language, source): explicit > owner profile > default English."""
    chosen = normalize_language(explicit)
    if chosen:
        return chosen, "explicit"
    data = profile_data or {}
    for key in ("language", "locale"):
        chosen = normalize_language(data.get(key))
        if chosen:
            return chosen, "profile"
    return DEFAULT_LANGUAGE, "default"


# Templates keyed by message; {"one", "other"} pairs pluralize on n == 1.
# Titles/quotes interpolated here are the owner's words, passed through
# verbatim in both languages.
_CATALOG: dict[str, dict[str, Any]] = {
    "en": {
        "all_clear": "All clear — nothing urgent right now.",
        "attention_off": "Owner attention policy is off.",
        "overdue_due": "Overdue: {title} (due {due})",
        "overdue_plain": "Overdue: {title}",
        "due_today_at": "Due today at {time}: {title}",
        "due_today": "Due today: {title}",
        "all_day": "All day: {title}",
        "all_day_short": "All day",
        "more_scheduled_today": "+ {n} more scheduled or due today",
        "overflow_overdue": "more overdue",
        "overflow_due_today": "more due today",
        "overflow_due_tomorrow": "more due tomorrow",
        "overflow_needs_review": "more needing review",
        "overflow_unaccepted_due": "more unaccepted due soon",
        "overflow_sensitive_due_count": "more private deadlines due soon",
        "ancient_overdue": {
            "one": "{n} older overdue obligation still open "
                   "(over a week) — counted, not named here",
            "other": "{n} older overdue obligations still open "
                     "(over a week) — counted, not named here",
        },
        "overflow_calendar_today": "more scheduled today",
        "needs_review_line": {
            "one": "{n} obligation needs review — date unclear",
            "other": "{n} obligations need review — date unclear",
        },
        "unreadable_line": {
            "one": "{n} photo couldn't be read",
            "other": "{n} photos couldn't be read",
        },
        "possible_answer": 'Possible answer to "{question}": "{quote}"',
        "more_answered": {
            "one": "+ {n} more answered question",
            "other": "+ {n} more answered questions",
        },
        "pending_inbox": {
            "one": "{n} item waiting for confirmation in Inbox",
            "other": "{n} items waiting for confirmation in Inbox",
        },
        "upcoming_due": "{title} (due {due})",
        "more_upcoming": "+ {n} more upcoming",
        "active_thread": "Active thread: {title}",
        "open_loops_line": {
            "one": "{n} open loop — {title}",
            "other": "{n} open loops — {title}",
        },
        "followup_proposals": {
            "one": "{n} follow-up proposal to review",
            "other": "{n} follow-up proposals to review",
        },
        "not_accepted": (
            "Possible deadline (not confirmed): {title} {when} {due}"
        ),
        "when_overdue": "was due",
        "when_due": "due",
        "missed_never_synced": (
            "Missed reminder: {title} was due to remind you at {when} "
            "but your phone never synced it."
        ),
        "missed_presumed_expired": (
            "Missed reminder: {title} was due to remind you at {when} "
            "but no fired report arrived from your phone, so it may "
            "never have fired."
        ),
        "awaiting_sync": {
            "one": "{n} reminder not synced to your phone — open LifeLog there.",
            "other": "{n} reminders not synced to your phone — open LifeLog there.",
        },
        "cadence_coming": {
            "one": "Coming up in {n} day: {title} ({cadence})",
            "other": "Coming up in {n} days: {title} ({cadence})",
        },
        "cadence_today": "Coming up today: {title} ({cadence})",
        "cadence_seasonal": "seasonal",
        "cadence_annual": "annual",
        "cadence_multi_year": "every few years",
        "cadence_decadal": "every ten years",
        "reason_ambiguous": "date is ambiguous",
        "reason_ambiguous_phrase": "date is ambiguous ({phrase})",
        "reason_conflict": "date conflicts with the board",
        "reason_conflict_phrase": "date conflicts with the board ({phrase})",
        "reason_past": "date is already past — check if still owed",
        "reason_unresolved": "needs review",
        "reason_unresolved_phrase": "couldn't resolve the date ({phrase})",
        "card_your_day": "Your day",
        "card_shapes": "Things that repeat, wait, or are owed to you",
        "card_open_loops": "Waiting on someone (or they on you)",
        "card_attribution": "Who is this from, and about?",
        "card_voice": "Questions by voice",
        "card_people": "People this is about",
        "card_reminder_timing": "When reminders land",
        "card_page_title": "Your day",
    },
    "fr": {
        "all_clear": "Tout est en ordre — rien d'urgent pour le moment.",
        "attention_off": "La politique d'attention du propriétaire est désactivée.",
        "overdue_due": "En retard : {title} (échéance {due})",
        "overdue_plain": "En retard : {title}",
        "due_today_at": "À faire aujourd'hui à {time} : {title}",
        "due_today": "À faire aujourd'hui : {title}",
        "all_day": "Toute la journée : {title}",
        "all_day_short": "Toute la journée",
        "more_scheduled_today": "+ {n} autres prévus ou à faire aujourd'hui",
        "overflow_overdue": "autres en retard",
        "overflow_due_today": "autres à faire aujourd'hui",
        "overflow_due_tomorrow": "autres à faire demain",
        "overflow_needs_review": "autres à vérifier",
        "overflow_unaccepted_due": "autres non acceptés à échéance proche",
        "overflow_sensitive_due_count":
            "autres échéances privées à échéance proche",
        "ancient_overdue": {
            "one": "{n} obligation plus ancienne toujours ouverte "
                   "(plus d'une semaine) — comptée, non nommée ici",
            "other": "{n} obligations plus anciennes toujours ouvertes "
                     "(plus d'une semaine) — comptées, non nommées ici",
        },
        "overflow_calendar_today": "autres prévus aujourd'hui",
        "needs_review_line": {
            "one": "{n} obligation à vérifier — date incertaine",
            "other": "{n} obligations à vérifier — dates incertaines",
        },
        "unreadable_line": {
            "one": "{n} photo illisible",
            "other": "{n} photos illisibles",
        },
        "possible_answer": "Réponse possible à « {question} » : « {quote} »",
        "more_answered": {
            "one": "+ {n} autre question répondue",
            "other": "+ {n} autres questions répondues",
        },
        "pending_inbox": {
            "one": "{n} élément en attente de confirmation dans la boîte de réception",
            "other": "{n} éléments en attente de confirmation dans la boîte de réception",
        },
        "upcoming_due": "{title} (échéance {due})",
        "more_upcoming": "+ {n} autres à venir",
        "active_thread": "Fil actif : {title}",
        "open_loops_line": {
            "one": "{n} boucle ouverte — {title}",
            "other": "{n} boucles ouvertes — {title}",
        },
        "followup_proposals": {
            "one": "{n} proposition de suivi à vérifier",
            "other": "{n} propositions de suivi à vérifier",
        },
        "not_accepted": (
            "Échéance possible (non confirmée) : {title} {when} {due}"
        ),
        "when_overdue": "était à faire le",
        "when_due": "à faire le",
        "missed_never_synced": (
            "Rappel manqué : {title} devait vous rappeler le {when}, "
            "mais votre téléphone ne l'a jamais synchronisé."
        ),
        "missed_presumed_expired": (
            "Rappel manqué : {title} devait vous rappeler le {when}, "
            "mais aucun rapport de déclenchement n'est arrivé de votre "
            "téléphone; il ne s'est peut-être jamais déclenché."
        ),
        "awaiting_sync": {
            "one": "{n} rappel non synchronisé avec votre téléphone — ouvrez LifeLog dessus.",
            "other": "{n} rappels non synchronisés avec votre téléphone — ouvrez LifeLog dessus.",
        },
        "cadence_coming": {
            "one": "Bientôt, dans {n} jour : {title} ({cadence})",
            "other": "Bientôt, dans {n} jours : {title} ({cadence})",
        },
        "cadence_today": "Aujourd'hui : {title} ({cadence})",
        "cadence_seasonal": "chaque saison",
        "cadence_annual": "chaque année",
        "cadence_multi_year": "tous les quelques années",
        "cadence_decadal": "tous les dix ans",
        "reason_ambiguous": "date ambiguë",
        "reason_ambiguous_phrase": "date ambiguë ({phrase})",
        "reason_conflict": "date en conflit avec le tableau",
        "reason_conflict_phrase": "date en conflit avec le tableau ({phrase})",
        "reason_past": "date déjà passée — vérifiez si c'est toujours dû",
        "reason_unresolved": "à vérifier",
        "reason_unresolved_phrase": "date impossible à déterminer ({phrase})",
        "card_your_day": "Votre journée",
        "card_shapes": "Ce qui se répète, attend, ou vous est dû",
        "card_open_loops": "En attente de quelqu'un (ou l'inverse)",
        "card_attribution": "De qui est-ce, et à propos de qui ?",
        "card_voice": "Questions par la voix",
        "card_people": "Les personnes concernées",
        "card_reminder_timing": "Quand les rappels arrivent",
        "card_page_title": "Votre journée",
    },
}


def msg(language: str | None, key: str, **values: Any) -> str:
    """Render one catalog message; unknown language/key falls back to EN."""
    lang = normalize_language(language) or DEFAULT_LANGUAGE
    template = _CATALOG[lang].get(key, _CATALOG[DEFAULT_LANGUAGE].get(key, key))
    if isinstance(template, dict):
        template = template["one" if values.get("n") == 1 else "other"]
    return str(template).format(**values)


def card_labels(language: str | None) -> dict[str, str]:
    """Section/card titles for the any-life surface in the owner's language."""
    lang = normalize_language(language) or DEFAULT_LANGUAGE
    return {
        key.removeprefix("card_"): str(value)
        for key, value in _CATALOG[lang].items()
        if key.startswith("card_") and isinstance(value, str)
    }


__all__ = [
    "DEFAULT_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "card_labels",
    "msg",
    "normalize_language",
    "resolve_language",
]
