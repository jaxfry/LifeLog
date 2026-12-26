"""Recover visible text from a single photo when remote vision cannot run."""

import asyncio
import os
import re
import shutil
from datetime import datetime

from app.services.date_phrases import find_deadline_phrase, resolve_obligation_deadline_detailed


async def recognize_text(jpeg: bytes) -> str | None:
    """Only the resized, re-encoded pixels enter the local OCR process."""
    binary = shutil.which("tesseract")
    if not binary:
        return None
    process = await asyncio.create_subprocess_exec(
        binary, "stdin", "stdout", "-l", "eng", "--psm", "6",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.defpath, "OMP_THREAD_LIMIT": "1"},
    )
    try:
        async with asyncio.timeout(15):
            output, _ = await process.communicate(jpeg)
    except TimeoutError:
        return None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    text = output.decode("utf-8", errors="replace").strip()
    return text if process.returncode == 0 and 0 < len(text) <= 16000 else None


def dated_lines(text: str, observed_at: datetime, timezone: str) -> list[tuple[str, str, str]]:
    """Suggest lines with an explicit title and a defensible due date.

    Abbreviated board dates ("due Fri Jan 8", "due Jan. 8") count. Past and
    format-ambiguous ("due 1/9") lines are suggested too: they land in the
    Inbox flagged, which beats silently dropping them. Self-contradictory
    (weekday conflict) and unresolvable lines are not suggested.
    """
    candidates = []
    for line in text.splitlines():
        quote = line.strip()
        if not 8 <= len(quote) <= 260 or re.search(
            r"(?i)\b(?:if|unless|maybe|or|cancelled|canceled|optional|was|isn.t|might|could)\b|[?;]", quote,
        ):
            continue
        match = find_deadline_phrase(quote)
        if not match or not match[0].casefold().startswith("due "):
            # Assessment lines state the day without "due": "Quiz on Jan 11".
            # Only an explicit calendar date counts, so "Movie night on
            # Friday" and "final is on Friday" stay unsuggested.
            on_match = re.match(
                r"^(.+?)\s+on\s+((?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)"
                r"[a-z]*\.?\s+\d{1,2}(?:\s*,?\s*\d{4})?|\d{1,2}/\d{1,2}(?:/\d{2,4})?)"
                r"(\s+(?:at\s+|@\s*)?\d{1,2}(?::\d{2})?\s*(?:am|pm))?\s*\.?$",
                quote, re.I,
            )
            if not on_match or not re.search(
                r"(?i)\b(?:quiz|exam|test|midterm|final|presentation|lab|assignment|"
                r"homework|hwk|essay|project|deadline)\b", on_match.group(1),
            ):
                continue
            title = on_match.group(1).strip(" \u2022*-\u2013\u2014:\t")
            expression = "on " + on_match.group(2) + (on_match.group(3) or "")
            resolution = resolve_obligation_deadline_detailed(
                expression, observed_at=observed_at, timezone_name=timezone,
                evidence_quote=quote,
            )
            if title and any(c.isalpha() for c in title) and resolution.status in {
                "resolved", "past", "ambiguous",
            }:
                candidates.append((quote, title, expression))
                if len(candidates) >= 12:
                    break
            continue
        _phrase, start, end = match
        title = quote[:start].strip(" \u2022*-\u2013\u2014:\t")
        if not title or not any(c.isalpha() for c in title):
            continue
        suffix = quote[end:].rstrip(" .")
        if suffix and not re.fullmatch(
            r"\s+(?:at\s+|@\s*)?(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2})", suffix, re.I,
        ):
            continue
        expression = quote[start:end] + suffix
        resolution = resolve_obligation_deadline_detailed(
            expression, observed_at=observed_at, timezone_name=timezone, evidence_quote=quote,
        )
        if resolution.status == "unknown":
            # Char-class OCR misread in the day ("Jan l5"): map l/I->1,
            # S->5, O->0 inside number-like tokens. The card is already
            # low-confidence flagged; quote keeps the verbatim line.
            mapped = re.sub(
                r"\b[0-9lIOS]+\b",
                lambda m: m.group().translate(
                    str.maketrans({"l": "1", "I": "1", "S": "5", "O": "0"}))
                if any(c.isdigit() for c in m.group()) else m.group(),
                expression,
            )
            if mapped != expression:
                retry = resolve_obligation_deadline_detailed(
                    mapped, observed_at=observed_at, timezone_name=timezone,
                    evidence_quote=quote,
                )
                if retry.status in {"resolved", "past", "ambiguous"}:
                    # Keep the verbatim expression (grounding requires it
                    # inside the quote); callers derive the normalized
                    # form via char_class_normalized().
                    resolution = retry
        if resolution.status in {"resolved", "past", "ambiguous"} and (
            not suffix or resolution.precision == "exact"
        ):
            candidates.append((quote, title, expression))
        if len(candidates) >= 12:
            break
    return candidates


def char_class_normalized(expression: str) -> str | None:
    """Digit-mapped form of a char-class misread, or None if unchanged."""
    mapped = re.sub(
        r"\b[0-9lIOS]+\b",
        lambda m: m.group().translate(
            str.maketrans({"l": "1", "I": "1", "S": "5", "O": "0"}))
        if any(c.isdigit() for c in m.group()) else m.group(),
        expression,
    )
    return mapped if mapped != expression else None
