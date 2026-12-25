"""Compatibility import for School callers; date arithmetic is a base capability."""

from app.services.date_phrases import resolve_date_phrase as resolve_academic_date_phrase
from app.services.date_phrases import (
    resolve_date_phrase_detailed as resolve_academic_date_phrase_detailed,
)

__all__ = ["resolve_academic_date_phrase", "resolve_academic_date_phrase_detailed"]
