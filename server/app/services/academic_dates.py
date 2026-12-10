"""Compatibility import for School callers; date arithmetic is a base capability."""

from app.services.date_phrases import resolve_date_phrase as resolve_academic_date_phrase

__all__ = ["resolve_academic_date_phrase"]
