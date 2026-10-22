"""Naive-UTC interval arithmetic shared by history and deterministic tools."""

from collections.abc import Iterable
from datetime import UTC, datetime

Interval = tuple[datetime, datetime]


def naive_utc(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo is not None else value


def union_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """Count overlapping observations once, including adjacent intervals."""
    normalized = [(naive_utc(start), naive_utc(end)) for start, end in intervals]
    ordered = sorted((start, end) for start, end in normalized if end > start)
    merged: list[Interval] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def interval_seconds(intervals: Iterable[Interval]) -> float:
    return sum((end - start).total_seconds() for start, end in union_intervals(intervals))


def subtract_intervals(intervals: Iterable[Interval], excluded: Iterable[Interval]) -> list[Interval]:
    """Remove observed idle windows without inventing activity in missing windows."""
    exclusions = union_intervals(excluded)
    result = []
    for start, end in union_intervals(intervals):
        cursor = start
        for left, right in exclusions:
            if right <= cursor or left >= end:
                continue
            if left > cursor:
                result.append((cursor, min(left, end)))
            cursor = max(cursor, right)
            if cursor >= end:
                break
        if cursor < end:
            result.append((cursor, end))
    return result
