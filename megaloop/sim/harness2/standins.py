"""Fallible AI stand-ins (DESIGN §5) — kill the oracle.

The extraction stand-in is a *reference extractor over rendered text*
(regex over obligation sentences a real model could read) plus a seeded
corruptor: misses, hallucinations, date/title digit shifts, same-name
entity confusion, confidence miscalibration. It never sees ground truth.
Profiles: good / typical / bad / fluent_bad (c6). Gate runs use
typical; bad must degrade loudly (system flags), never silently — the
scorer checks that. fluent_bad models a confident modern model gone
wrong: fluent misreads (plausible entity/verb swaps and same-weekday
date shifts, stated at 0.93-0.99 confidence with a real quote that
does not support the claim) and hallucinated extraction (invented
obligations built from entities actually in the text, borrowed
citation). Its errors look right; only cross-checking catches them.

Also: OCR transcript corruptor, summarizer omission/staleness, assistant
synthesis (date-swap) error. All seeded; realized error counts are logged
so a run can prove the stand-in actually erred at the profile rate.
"""
from __future__ import annotations

import json
import random
import re
from collections import Counter
from datetime import date, timedelta

PROFILES = {
    "good":    {"miss": 0.02, "halluc": 0.005, "date_shift": 0.01, "title_swap": 0.005,
                "miscalibrated": 0.05, "ocr_line_loss": 0.02, "summary_omit": 0.05,
                "summary_stale": 0.02, "assistant_swap": 0.01},
    "typical": {"miss": 0.08, "halluc": 0.02, "date_shift": 0.04, "title_swap": 0.02,
                "miscalibrated": 0.20, "ocr_line_loss": 0.08, "summary_omit": 0.15,
                "summary_stale": 0.08, "assistant_swap": 0.04},
    "bad":     {"miss": 0.20, "halluc": 0.06, "date_shift": 0.10, "title_swap": 0.05,
                "miscalibrated": 0.50, "ocr_line_loss": 0.30, "summary_omit": 0.35,
                "summary_stale": 0.20, "assistant_swap": 0.10},
    "fluent_bad": {"miss": 0.15, "halluc": 0.04, "date_shift": 0.08,
                   "title_swap": 0.04, "miscalibrated": 0.85,
                   "ocr_line_loss": 0.25, "summary_omit": 0.30,
                   "summary_stale": 0.18, "assistant_swap": 0.10,
                   "fluent_misread": 0.18, "halluc_extract": 0.10},
}

# Fluent-misread vocabulary: plausible same-register swaps a model makes
# when it paraphrases instead of copying (report->summary etc.).
_FLUENT_SWAPS = [
    ("report", "summary"), ("summary", "report"), ("invoice", "statement"),
    ("payment", "deposit"), ("renewal", "extension"), ("form", "application"),
    ("notes", "minutes"), ("appointment", "checkup"), ("licence", "permit"),
    ("license", "permit"), ("bundle", "package"), ("parts", "supplies"),
    ("claim", "request"), ("draft", "outline"), ("review", "audit"),
]
_HALLUC_TEMPLATES = [
    "Submit {thing} summary to {who}",
    "Confirm {thing} appointment with {who}",
    "Pay {thing} renewal fee",
    "Send signed {thing} form to {who}",
    "Book follow-up meeting with {who} about {thing}",
]

OBL_RE = re.compile(r"Reminder: (.+?) is due (\d{4}-\d{2}-\d{2})")
DONE_RE = re.compile(r"Completed today: (.+?)\. No longer outstanding")
CANCEL_RE = re.compile(r"cancelled and no longer required: (.+?)\.")
STATEMENT_HINTS = ("Stop recommending", "Stop suggesting", "has ended", "CANARY-")


class Standin:
    def __init__(self, profile: str, rng: random.Random):
        assert profile in PROFILES, profile
        self.profile_name = profile
        self.p = PROFILES[profile]
        self.rng = rng
        self.stats: Counter = Counter()

    # -- extraction: text -> proposals (no ground truth) ------------------
    def extract(self, text: str) -> list[dict]:
        out: list[dict] = []
        for m in OBL_RE.finditer(text):
            self.stats["obligations_seen"] += 1
            if self.rng.random() < self.p["miss"]:
                self.stats["missed"] += 1
                continue
            title, due = m.group(1).strip(), m.group(2)
            quote = m.group(0)
            corrupted = False
            if self.rng.random() < self.p["date_shift"]:
                shift = self.rng.choice([1, -1, 7, -7])
                try:
                    due = (date.fromisoformat(due) + timedelta(days=shift)).isoformat()
                    corrupted = True
                    self.stats["date_shifted"] += 1
                except ValueError:
                    pass
            if self.rng.random() < self.p["title_swap"]:
                title = re.sub(r"\d", lambda d: str((int(d.group()) + 1) % 10), title, count=1)
                corrupted = True
                self.stats["title_swapped"] += 1
            fluent = False
            if self.p.get("fluent_misread") and \
                    self.rng.random() < self.p["fluent_misread"]:
                fluent = True
                corrupted = True
                self.stats["fluent_misread"] += 1
                mode = self.rng.random()
                if mode < 0.45:
                    # same-weekday date shift: fluent, calendar-plausible
                    try:
                        shift = self.rng.choice([7, -7, 14])
                        due = (date.fromisoformat(due) +
                               timedelta(days=shift)).isoformat()
                        self.stats["fluent_date_shift"] += 1
                    except ValueError:
                        pass
                elif mode < 0.8:
                    low = title.lower()
                    for a, b in _FLUENT_SWAPS:
                        if a in low:
                            title = re.sub(a, b, title, count=1,
                                           flags=re.IGNORECASE)
                            self.stats["fluent_title_swap"] += 1
                            break
                    else:
                        title = title + " (revised)"
                        self.stats["fluent_title_swap"] += 1
                else:
                    # entity swap: replace a capitalized name in the
                    # title with another capitalized name from the text
                    names = [n for n in re.findall(r"\b[A-Z][a-z]{2,}\b", text)
                             if n not in title]
                    caps = re.findall(r"\b[A-Z][a-z]{2,}\b", title)
                    if names and caps:
                        title = title.replace(caps[0], self.rng.choice(names), 1)
                        self.stats["fluent_entity_swap"] += 1
            conf = 0.99 if (corrupted and self.rng.random() < self.p["miscalibrated"]) \
                else round(self.rng.uniform(0.75, 0.95), 2)
            out.append({"kind": "commitment", "title": title, "due_expression": due,
                        "quote": quote, "intent": "obligation", "operation": "track",
                        "confidence": conf})
        for m in DONE_RE.finditer(text):
            if self.rng.random() < self.p["miss"]:
                self.stats["missed_completion"] += 1
                continue
            out.append({"kind": "commitment", "title": m.group(1).strip(),
                        "due_expression": None, "quote": m.group(0),
                        "intent": "completed", "operation": "finished", "confidence": 0.9})
        for m in CANCEL_RE.finditer(text):
            out.append({"kind": "statement", "title": None, "due_expression": None,
                        "quote": m.group(0),
                        "statement": f"Cancelled, no longer required: {m.group(1).strip()}",
                        "confidence": 0.9})
        for line in text.splitlines():
            if any(h in line for h in STATEMENT_HINTS) and "Subject:" not in line:
                out.append({"kind": "statement", "title": None, "due_expression": None,
                            "quote": line.strip()[:300], "statement": line.strip()[:300],
                            "confidence": 0.9})
        if out and self.rng.random() < self.p["halluc"]:
            self.stats["hallucinated"] += 1
            base = self.rng.choice(out)
            out.append({"kind": "commitment", "title": "Submit invented quarterly report",
                        "due_expression": "2027-02-15", "quote": base["quote"],
                        "intent": "obligation", "operation": "track", "confidence": 0.92})
        if out and self.p.get("halluc_extract"):
            # Invented obligations per real obligation seen, built from
            # entities in the text so they read as grounded; quote is
            # borrowed from a real extraction (citation does not support
            # the claim — the fluent failure mode).
            seen = sum(1 for o in out if o.get("intent") == "obligation")
            names = sorted(set(re.findall(r"\b[A-Z][a-z]{2,}(?: [A-Z][a-z]{2,})?\b", text)))
            things = [w for w in ("quarterly", "annual", "registration",
                                  "insurance", "membership", "tuition",
                                  "parking", "equipment") if w in text.lower()] \
                or ["quarterly", "registration"]
            for _ in range(seen):
                if self.rng.random() >= self.p["halluc_extract"]:
                    continue
                self.stats["hallucinated_extraction"] += 1
                base = self.rng.choice(out)
                who = self.rng.choice(names) if names else "the office"
                title = self.rng.choice(_HALLUC_TEMPLATES).format(
                    thing=self.rng.choice(things), who=who)
                try:
                    due = (date.fromisoformat(base.get("due_expression") or "2027-02-15")
                           + timedelta(days=self.rng.choice([3, 5, 9, 12]))).isoformat()
                except ValueError:
                    due = "2027-02-15"
                out.append({"kind": "commitment", "title": title,
                            "due_expression": due, "quote": base["quote"],
                            "intent": "obligation", "operation": "track",
                            "confidence": round(self.rng.uniform(0.9, 0.98), 2)})
        return out

    # -- OCR corruptor ------------------------------------------------------
    def corrupt_transcript(self, text: str, quality: str = "normal") -> str:
        loss = self.p["ocr_line_loss"] * (3 if quality == "low" else 1)
        lines = []
        for ln in text.splitlines():
            if self.rng.random() < loss:
                self.stats["ocr_lines_dropped"] += 1
                continue
            ln = re.sub(r"[1378]", lambda d: {"1": "7", "7": "1", "3": "8", "8": "3"}[d.group()]
                        if self.rng.random() < 0.03 else d.group(), ln)
            lines.append(ln)
        return "\n".join(lines)

    # -- summarizer: omission + stale carryover -----------------------------
    def summarize(self, prompt: str, stale_line: str | None = None) -> dict:
        caps = prompt.split("Additional captures and notes")[-1]
        lines = [ln.strip() for ln in caps.splitlines() if ln.strip()]
        kept = [ln for ln in lines if self.rng.random() >= self.p["summary_omit"]][:8]
        if stale_line and self.rng.random() < self.p["summary_stale"]:
            kept.append(stale_line)
            self.stats["summary_stale_injected"] += 1
        summary = "Simulated DayStory (fallible extractive stand-in). " + " ".join(kept)[:600]
        return {"summary": summary, "key_activities": kept[:6], "open_loops": [],
                "productivity_score": None, "mood": None, "inferences": [], "episodes": []}


def make_reader_model(standin: Standin):
    """FunctionModel for intelligence._configured_model(EXTRACTION)."""
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
    from pydantic_ai.models.function import FunctionModel

    async def reader_model(messages, info):
        prompt = next(part.content for m in messages if isinstance(m, ModelRequest)
                      for part in m.parts if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        proposals, abstained = [], []
        for item in payload.get("evidence", []):
            text = item.get("text") or ""
            found = standin.extract(text)
            if not found:
                abstained.append(item["span_id"])
                continue
            for f in found:
                if f["kind"] == "statement":
                    obs = {"kind": "statement", "confidence": f["confidence"],
                           "statement": f["statement"], "quote": f["quote"]}
                else:
                    obs = {"kind": "commitment", "confidence": f["confidence"],
                           "statement": f["quote"], "quote": f["quote"],
                           "action": {"title": f["title"], "intent": f["intent"],
                                      "operation": f["operation"],
                                      "due_expression": f["due_expression"],
                                      "deadline_quote": f["quote"] if f["due_expression"] else None,
                                      "reminder_quote": None}}
                proposals.append({"span_id": item["span_id"], "observation": obs})
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": f"Fallible stand-in reading ({standin.profile_name})",
            "proposals": proposals, "abstained_span_ids": abstained})])

    return FunctionModel(reader_model)


def make_assistant_model(standin: Standin):
    """Extractive assistant over real tools + seeded synthesis date-swap."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
    from pydantic_ai.models.function import FunctionModel

    async def assistant_model(messages, info):
        tool_returns, question = [], ""
        for m in messages:
            for part in getattr(m, "parts", []):
                if isinstance(part, ToolReturnPart):
                    tool_returns.append((part.tool_name, part.content))
                elif isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    question = part.content
        question = question.split("Possible matches.")[0].strip()[-300:]
        called = {name for name, _ in tool_returns}
        tool_names = {t.name for t in info.function_tools}
        if "list_open_deadlines" not in called and "list_open_deadlines" in tool_names:
            return ModelResponse(parts=[ToolCallPart("list_open_deadlines", {"limit": 30})])
        if "search_lifelog" not in called and "search_lifelog" in tool_names:
            return ModelResponse(parts=[ToolCallPart(
                "search_lifelog", {"query": question or "deadlines", "limit": 6})])
        lines, dates = [], []
        for name, content in tool_returns:
            if not isinstance(content, dict):
                continue
            if name == "list_open_deadlines":
                marker = content.get("citation", "")
                for dl in content.get("deadlines", [])[:30]:
                    due = dl.get("due_date") or dl.get("due_at") or "no date"
                    dates.append(str(due))
                    lines.append(f"- {dl.get('title')} due {due} {marker}.")
                if not content.get("deadlines"):
                    lines.append(f"No recorded open deadlines were found {marker}.")
            elif name == "search_lifelog":
                for hit in content.get("hits", [])[:6]:
                    marker = hit.get("citation", "")
                    excerpt = re.sub(r"\.\s+", " · ",
                                     str(hit.get("content") or hit.get("quote") or ""))[:240]
                    lines.append(f"- {hit.get('title') or 'Record'}: {excerpt} {marker}.")
                if not content.get("hits"):
                    lines.append("No recorded search matches were found.")
        answer = "\n".join(lines)[:6000] if lines else "No recorded matches were found."
        # synthesis error: swap two due dates in the phrased answer
        uniq = sorted(set(d for d in dates if d != "no date"))
        if len(uniq) >= 2 and standin.rng.random() < standin.p["assistant_swap"]:
            a, b = uniq[0], uniq[-1]
            answer = answer.replace(a, "\x00").replace(b, a).replace("\x00", b)
            standin.stats["assistant_date_swapped"] += 1
        return ModelResponse(parts=[TextPart(answer)])

    return FunctionModel(assistant_model)
