"""Date resolution against how classroom boards actually write dates.

Anchor for every case: photographed 2026-12-24 10:00 America/Vancouver
(18:00 naive UTC), a Thursday. Jan 8 2027 is a Friday; Dec 18 2026 was a
Friday six days earlier.
"""

from datetime import datetime

import pytest

ANCHOR = datetime(2026, 12, 24, 18, 0)  # naive UTC == 10:00 Vancouver
TZ = "America/Vancouver"


def resolve(phrase, **kwargs):
    from app.services.date_phrases import resolve_obligation_deadline_detailed

    return resolve_obligation_deadline_detailed(
        phrase, observed_at=ANCHOR, timezone_name=TZ, **kwargs
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("Fri Jan 8", "2027-01-08"),  # was 2026-12-25: next Friday won
        ("due Fri Jan 8", "2027-01-08"),
        ("Friday, January 8", "2027-01-08"),
        ("Jan 13", "2027-01-13"),
        ("Jan. 8", "2027-01-08"),
        ("JAN 8", "2027-01-08"),
        ("jan. 8th", "2027-01-08"),
        ("Jan 8, 2027", "2027-01-08"),
        ("Jan 8 2027", "2027-01-08"),
        ("8 Jan", "2027-01-08"),
        ("8th of Jan", "2027-01-08"),
        ("Aug 15", "2027-08-15"),  # >120 days past in anchor year: next cycle
        ("tomorrow", "2026-12-25"),
        ("next Tuesday", "2026-12-29"),
        ("Tuesday", "2026-12-29"),
        ("this Friday", "2026-12-25"),
        ("in 2 weeks", "2027-01-07"),
        ("in two weeks", "2027-01-07"),
        ("in a week", "2026-12-31"),
        ("end of week", "2026-12-27"),
        ("end of the month", "2026-12-31"),
    ],
)
def test_board_dates_resolve(phrase: str, expected: str) -> None:
    result = resolve(phrase)
    assert result.due_date == expected
    assert result.status == "resolved"
    assert not result.needs_review


@pytest.mark.unit
def test_recent_past_date_is_flagged_past_not_rolled_a_year() -> None:
    result = resolve("Dec 18")
    assert result.due_date == "2026-12-18"
    assert result.status == "past"
    assert "past_due" in result.flags
    assert result.needs_review


@pytest.mark.unit
def test_explicit_past_year_is_flagged_past() -> None:
    result = resolve("Jan 8, 2026")
    assert result.due_date == "2026-01-08"
    assert result.status == "past"


@pytest.mark.unit
def test_weekday_conflict_surfaces_candidates_and_commits_no_date() -> None:
    # Jan 8 2027 is a Friday, not a Monday. Neither token may silently win.
    result = resolve("Mon Jan 8")
    assert result.status == "conflict"
    assert result.due_date is None
    assert result.due_at is None
    assert "weekday_conflict" in result.flags
    assert result.needs_review
    assert "2027-01-08" in result.candidates  # the month/day reading
    assert "2027-01-11" in result.candidates  # nearest Monday to it


@pytest.mark.unit
def test_numeric_date_is_ambiguous_with_provisional_earliest_future() -> None:
    result = resolve("1/9")
    assert result.status == "ambiguous"
    assert "ambiguous_numeric" in result.flags
    assert result.needs_review
    # Provisional: nearest future reading, never silent dateless.
    assert result.due_date == "2027-01-09"
    # Sep 1 reading is 114 days past: kept as a past candidate, not rolled.
    assert set(result.candidates) == {"2027-01-09", "2026-09-01"}


@pytest.mark.unit
@pytest.mark.parametrize(
    "phrase,expected,status",
    [
        ("13/9", "2026-09-13", "past"),  # only day-first is a real date
        ("9/13", "2026-09-13", "past"),  # only month-first is a real date
        ("9/9", "2026-09-09", "past"),  # both readings agree
        ("1/9/2027", "2027-01-09", "ambiguous"),  # explicit year, format still ambiguous
    ],
)
def test_numeric_dates_with_one_reading_resolve(phrase: str, expected: str, status: str) -> None:
    result = resolve(phrase)
    assert result.due_date == expected
    assert result.status == status
    if phrase == "1/9/2027":
        assert set(result.candidates) == {"2027-01-09", "2027-09-01"}


@pytest.mark.unit
@pytest.mark.parametrize("phrase", ["sometime soon", "Jan 32", "Feb 30", "Feb 29", "next month", "13/13"])
def test_unresolvable_dates_are_explicit_needs_review(phrase: str) -> None:
    result = resolve(phrase)
    assert result.status == "unknown"
    assert result.due_date is None
    assert result.needs_review
    assert "needs_review" in result.flags


@pytest.mark.unit
def test_model_normalization_must_be_grounded_in_verbatim() -> None:
    # Expanding an abbreviation adds no information: allowed, flagged.
    ok = resolve("the 8th of Jan", normalized_phrase="January 8")
    assert ok.due_date == "2027-01-08"
    # Inventing a month/day the board never wrote: rejected.
    invented = resolve("after the break", normalized_phrase="January 8")
    assert invented.due_date is None
    assert invented.status == "unknown"
    assert "normalized_rejected" in invented.flags


@pytest.mark.unit
def test_verbatim_resolution_wins_over_normalized() -> None:
    result = resolve("Jan 13", normalized_phrase="January 8")
    assert result.due_date == "2027-01-13"
    assert result.status == "resolved"


@pytest.mark.unit
def test_tuple_api_stays_compatible() -> None:
    from app.services.date_phrases import resolve_date_phrase, resolve_obligation_deadline

    assert resolve_obligation_deadline(
        "Fri Jan 8", observed_at=ANCHOR, timezone_name=TZ
    ) == (None, "2027-01-08", "date")
    due_at, precision = resolve_date_phrase("Jan 8 at 3 PM", observed_at=ANCHOR, timezone_name=TZ)
    assert due_at == datetime(2027, 1, 8, 22, 0)  # 15:00 Vancouver (UTC-7) == 22:00 UTC
    assert precision == "exact"
    # Conflict stays dateless through the old API too (never a silent pick).
    assert resolve_obligation_deadline(
        "Mon Jan 8", observed_at=ANCHOR, timezone_name=TZ
    ) == (None, None, "unknown")


@pytest.mark.unit
def test_dated_lines_accept_abbreviated_board_dates() -> None:
    from app.services.local_ocr import dated_lines

    text = "\n".join(
        [
            "Physics problem set 7 due Fri Jan 8",
            "Lab report due Jan 13",
            "English essay due 1/9",
            "Quiz corrections due Dec 18",
            "Reading due Jan. 8, 2027",
            "Mystery due Mon Jan 8",  # weekday conflict: not suggested
            "Movie night Friday",
        ]
    )
    items = dated_lines(text, ANCHOR, TZ)
    titles = [title for _quote, title, _due in items]
    assert titles == [
        "Physics problem set 7",
        "Lab report",
        "English essay",
        "Quiz corrections",
        "Reading",
    ]


@pytest.mark.unit
def test_deadline_phrase_finds_abbreviated_dates() -> None:
    from app.services.date_phrases import find_deadline_phrase

    found = find_deadline_phrase("Problem set due Fri Jan 8 in class")
    assert found is not None
    assert found[0] == "due Fri Jan 8"


@pytest.mark.unit
def test_sept_abbreviation_with_future_anchor() -> None:
    from app.services.date_phrases import resolve_obligation_deadline_detailed

    result = resolve_obligation_deadline_detailed(
        "Sept. 3", observed_at=datetime(2026, 8, 30, 18, 0), timezone_name=TZ
    )
    assert result.due_date == "2026-09-03"
    assert result.status == "resolved"


@pytest.mark.unit
def test_inbox_description_lines_name_uncertainty() -> None:
    from app.services.date_phrases import describe_resolution

    assert describe_resolution(resolve("Fri Jan 8"), "Fri Jan 8") == (
        'Due 2027-01-08 (from "Fri Jan 8").'
    )
    assert "already past" in describe_resolution(resolve("Dec 18"), "Dec 18")
    ambiguous = describe_resolution(resolve("1/9"), "1/9")
    assert "2027-01-09" in ambiguous and "2026-09-01" in ambiguous
    conflict = describe_resolution(resolve("Mon Jan 8"), "Mon Jan 8")
    assert "2027-01-08" in conflict and "2027-01-11" in conflict
    assert "Needs review" in describe_resolution(resolve("sometime soon"), "sometime soon")


@pytest.mark.unit
def test_grounding_keeps_verbatim_and_allows_normalized_expansion() -> None:
    """The anti-hallucination guard still requires verbatim evidence, but a
    normalized expansion alongside it no longer kills the action."""
    from app.services.note_reading import ReadingAction, ReadingObservation, _grounded_observation

    text = "Physics problem set 7 due Fri Jan 8"
    observation = ReadingObservation(
        kind="obligation",
        statement=text,
        quote=text,
        confidence=0.9,
        action=ReadingAction(
            title="Physics problem set 7",
            intent="obligation",
            due_expression="Fri Jan 8",
            due_expression_normalized="Friday, January 8",
            deadline_quote=text,
        ),
    )
    grounded = _grounded_observation(text, observation, {})
    assert grounded is not None
    assert grounded["action"]["due_expression"] == "Fri Jan 8"
    assert grounded["action"]["due_expression_normalized"] == "Friday, January 8"
    assert grounded["action_grounding_rejected"] is False

    # A non-verbatim due_expression is still rejected outright.
    observation.action.due_expression = "Friday, January 8"
    grounded = _grounded_observation(text, observation, {})
    assert grounded is not None
    assert grounded["action"] is None
    assert grounded["action_grounding_rejected"] is True
