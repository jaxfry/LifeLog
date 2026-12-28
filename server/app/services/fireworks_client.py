"""DU: Fireworks cheap-model client via the Secure Vault helper.

The raw Fireworks key never enters this process, its environment, or
any ledger row. The only transport is the operator-configured helper
subprocess (``FIREWORKS_HELPER_PATH``), which holds the credential
through Muse's Secure Vault surrogate and prints one JSON object:
``served_model`` / ``model`` / ``content`` / ``usage`` (tokens +
provider-reported ``cost``).

Contract, enforced here so no caller can weaken it:

- Pinned model only. ``auto`` / any router name is refused at
  construction, and a reply whose served model is missing or does
  not match the pin raises :class:`ModelUnavailable` -- evidence may
  never claim the pinned cheap model when a router served something
  else (or nothing identifiable).
- DV: reasoning is OFF by default. Probe 2026-12-27 (synthetic,
  pinned model): ``reasoning_effort="none"`` is accepted, reasoning
  tokens 0, and a 120-item synthetic nightly packet answered valid
  JSON in 3.5s/649 out-tokens vs baseline 31s, finish=length,
  truncated JSON (reasoning burned 6939 of 8192); "low" took 10.2s.
  The helper takes the effort as argv[4]; an old helper ignores it
  (reasoning stays on -- update the helper, see
  scripts/fireworks_chat.py). With reasoning on, the 2000 floor
  still applies; off, per-purpose budgets (model_layer
  PURPOSE_MAX_TOKENS) cap each call under the configured ceiling.
- Failure abstains loudly: helper missing, nonzero exit, timeout,
  unparseable stdout, empty content, or served-model mismatch all
  raise ``ModelUnavailable`` with a content-free reason. Callers
  already queue/banner on that type; nothing here invents output,
  retries silently, or falls back to another provider.
- SS stall breaker (smoke c38 day-0 hang): a per-call timeout alone
  does not bound a tick -- ~6 sequential lane calls/day each
  stalling to the 75s timeout burns a whole cell inside sim day 0
  with no score and no attribution, and the timed-out helper was
  left running as an orphan. Now: a timed-out/cancelled helper is
  killed and reaped, and after ``breaker_threshold`` consecutive
  timeouts the circuit opens for ``breaker_cooldown_seconds``
  (process-wide, keyed by helper+model, because lane callers
  construct a fresh client per lane run): further calls abstain
  immediately with a labelled reason and queue exactly like any
  other ``ModelUnavailable``. After the cooldown the next call is
  the probe -- success closes the circuit, another timeout
  re-opens it. Fast failures (nonzero exit, bad JSON) do not trip
  the breaker; they are already cheap and loud.
- Cost is the provider-reported ``usage.cost`` when present, else
  computed at the pinned rates ($0.15 in / $0.60 out per 1M) and
  labelled computed. Latency is wall time around the subprocess.

This client is only the transport. Ratification, packet walls,
sensitive-consent screening, egress-ledger-before-call, and nested
cost caps all live in the lane callers and bind exactly as they do
for the DeepSeek-direct client -- ``remote = True`` keeps every
remote-egress wall in force.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services.model_layer import (
    EvidencePacket,
    ModelResponse,
    ModelUnavailable,
    build_prompt,
    purpose_max_tokens,
)

PINNED_MODEL = "accounts/fireworks/models/deepseek-v4p1-flash-1214"
INPUT_USD_PER_1M = 0.15
OUTPUT_USD_PER_1M = 0.60
MIN_MAX_TOKENS = 2000  # floor only while reasoning is on
DEFAULT_MAX_TOKENS = 8192  # configured ceiling; purposes cap below it
REASONING_EFFORTS = frozenset({"none", "low", "medium", "high"})
DEFAULT_REASONING_EFFORT = "none"


def _is_router(model: str) -> bool:
    lowered = model.strip().casefold()
    return lowered in {"auto", "router"} or "router" in lowered


def served_matches_pin(served: str | None, pinned: str) -> bool:
    """Fireworks reports the short name (``deepseek-v4p1-flash-1214``)
    for a pinned ``accounts/fireworks/models/...`` request. Accept
    exact or basename equality; anything else is not the pin."""
    if not served:
        return False
    served = served.strip()
    return served == pinned or served == pinned.rsplit("/", 1)[-1]


def fireworks_configured() -> bool:
    """Operator configured the helper and it exists. No key material
    is read here -- existence of the helper path is the whole check,
    so status surfaces can call this without touching a secret."""
    helper = getattr(settings, "FIREWORKS_HELPER_PATH", None)
    return bool(helper) and Path(str(helper)).is_file()


BREAKER_THRESHOLD = 2
BREAKER_COOLDOWN_SECONDS = 120.0

# SS: process-wide stall-breaker state, keyed by (helper, model).
# Lane callers build a fresh client per lane run, so per-instance
# state would reset every lane and never bound a tick.
_BREAKER: dict[tuple[str, str], dict[str, float]] = {}


def reset_breaker() -> None:
    """Test seam: forget all breaker state."""
    _BREAKER.clear()


@dataclass
class FireworksConfig:
    helper_path: str
    model: str = PINNED_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_seconds: float = 180.0
    reasoning_effort: str = DEFAULT_REASONING_EFFORT
    breaker_threshold: int = BREAKER_THRESHOLD
    breaker_cooldown_seconds: float = BREAKER_COOLDOWN_SECONDS

    @classmethod
    def from_settings(cls) -> "FireworksConfig":
        return cls(
            helper_path=str(
                getattr(settings, "FIREWORKS_HELPER_PATH", "") or ""),
            model=str(getattr(settings, "FIREWORKS_MODEL", None)
                      or PINNED_MODEL),
            max_tokens=int(getattr(settings, "FIREWORKS_MAX_TOKENS", None)
                           or DEFAULT_MAX_TOKENS),
            timeout_seconds=float(
                getattr(settings, "FIREWORKS_TIMEOUT_SECONDS", None)
                or 180.0),
            reasoning_effort=str(
                getattr(settings, "FIREWORKS_REASONING_EFFORT", None)
                or DEFAULT_REASONING_EFFORT),
            breaker_threshold=int(
                getattr(settings, "FIREWORKS_BREAKER_THRESHOLD", None)
                or BREAKER_THRESHOLD),
            breaker_cooldown_seconds=float(
                getattr(settings, "FIREWORKS_BREAKER_COOLDOWN_SECONDS",
                        None)
                or BREAKER_COOLDOWN_SECONDS),
        )


class FireworksHelperModelClient:
    """ModelClient protocol over the helper subprocess."""

    provider = "fireworks"
    remote = True

    def __init__(self, config: FireworksConfig | None = None) -> None:
        self.config = config or FireworksConfig.from_settings()
        if _is_router(self.config.model):
            raise ModelUnavailable(
                "fireworks auto/router model refused: evidence must "
                f"name a pinned model, got {self.config.model!r}")
        self.model = self.config.model
        effort = str(self.config.reasoning_effort or "none").strip().casefold()
        if effort not in REASONING_EFFORTS:
            raise ModelUnavailable(
                f"fireworks reasoning_effort {effort!r} not in "
                f"{sorted(REASONING_EFFORTS)}; refusing to guess")
        self.reasoning_effort = effort
        self.max_tokens = int(self.config.max_tokens)
        if self.reasoning_effort != "none":
            self.max_tokens = max(MIN_MAX_TOKENS, self.max_tokens)
        # Content-free per-call metadata for evidence aggregation.
        self.calls: list[dict[str, Any]] = []
        self.breaker_abstentions = 0

    def _breaker_state(self) -> dict[str, float]:
        key = (str(self.config.helper_path), self.model)
        return _BREAKER.setdefault(
            key, {"consecutive_timeouts": 0.0, "open_until": 0.0})

    def effective_max_tokens(self, purpose: str | None) -> int:
        budget = min(self.max_tokens, purpose_max_tokens(purpose)) \
            if purpose else self.max_tokens
        if self.reasoning_effort != "none":
            budget = max(MIN_MAX_TOKENS, budget)
        return max(64, budget)

    async def complete(self, packet: EvidencePacket,
                       prompt: str | None = None,
                       purpose: str | None = None) -> ModelResponse:
        helper = Path(self.config.helper_path)
        if not self.config.helper_path or not helper.is_file():
            raise ModelUnavailable(
                "fireworks helper not configured/found "
                "(FIREWORKS_HELPER_PATH); abstaining, no egress")
        text = prompt if prompt is not None else build_prompt(packet)
        max_tokens = self.effective_max_tokens(purpose)
        breaker = self._breaker_state()
        now = time.monotonic()
        if breaker["open_until"] > now:
            self.breaker_abstentions += 1
            raise ModelUnavailable(
                "fireworks stall breaker open after "
                f"{int(breaker['consecutive_timeouts'])} consecutive "
                "helper timeouts; abstaining without egress, "
                f"probe in {breaker['open_until'] - now:.0f}s")
        started = time.monotonic()
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, str(helper), self.model, text,
                str(max_tokens), self.reasoning_effort,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self.config.timeout_seconds)
        except TimeoutError as exc:
            # SS: kill + reap -- a timed-out helper left running is
            # an orphan still holding the provider request (and, in
            # smoke, still burning the segment it already killed).
            if proc is not None and proc.returncode is None:
                proc.kill()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except (TimeoutError, asyncio.CancelledError):
                    pass
            breaker["consecutive_timeouts"] += 1
            if breaker["consecutive_timeouts"] >= max(
                    1, self.config.breaker_threshold):
                breaker["open_until"] = (
                    time.monotonic()
                    + self.config.breaker_cooldown_seconds)
            raise ModelUnavailable(
                f"fireworks helper timed out after "
                f"{self.config.timeout_seconds:.0f}s; abstaining") from exc
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                proc.kill()
            raise
        except OSError as exc:
            raise ModelUnavailable(
                f"fireworks helper could not start: {exc}") from exc
        breaker["consecutive_timeouts"] = 0.0
        breaker["open_until"] = 0.0
        latency_ms = int(round((time.monotonic() - started) * 1000))
        if proc.returncode != 0:
            # stderr tail only: provider/helper errors, never the
            # prompt (argv) and never key material (helper holds it).
            tail = stderr.decode("utf-8", "replace").strip()[-300:]
            raise ModelUnavailable(
                f"fireworks helper exited {proc.returncode}: {tail}")
        try:
            data = json.loads(stdout.decode("utf-8", "replace"))
        except ValueError as exc:
            raise ModelUnavailable(
                "fireworks helper stdout is not JSON; abstaining") from exc
        if not isinstance(data, dict):
            raise ModelUnavailable(
                "fireworks helper stdout is not a JSON object; abstaining")
        served = data.get("served_model") or data.get("model")
        if _is_router(str(served or "")) or not served_matches_pin(
                str(served) if served else None, self.model):
            raise ModelUnavailable(
                f"fireworks served model {served!r} does not match "
                f"pinned {self.model!r}; refusing to label this "
                "pinned-cheap evidence")
        content = data.get("content")
        usage = data.get("usage") if isinstance(
            data.get("usage"), dict) else {}
        input_tokens = int(usage.get("prompt_tokens") or 0)
        output_tokens = int(usage.get("completion_tokens") or 0)
        reported = usage.get("cost")
        if isinstance(reported, (int, float)) and reported >= 0:
            cost_usd, cost_source = float(reported), "provider_reported"
        else:
            cost_usd = (input_tokens * INPUT_USD_PER_1M
                        + output_tokens * OUTPUT_USD_PER_1M) / 1_000_000
            cost_source = "computed_pinned_rate"
        self.calls.append({
            "served_model": str(served), "input_tokens": input_tokens,
            "output_tokens": output_tokens, "cost_usd": cost_usd,
            "cost_source": cost_source, "latency_ms": latency_ms,
            "purpose": purpose, "max_tokens": max_tokens,
            "reasoning_effort": self.reasoning_effort})
        if not isinstance(content, str) or not content.strip():
            raise ModelUnavailable(
                "fireworks reply had empty content (reasoning may "
                f"have burned max_tokens={max_tokens} at "
                f"effort={self.reasoning_effort}); "
                f"usage in={input_tokens} out={output_tokens} "
                f"cost_usd={cost_usd:.6f}; abstaining loudly")
        return ModelResponse(
            raw_text=content, provider=self.provider, model=self.model,
            input_tokens=input_tokens, output_tokens=output_tokens,
            cost_usd=cost_usd, latency_ms=latency_ms,
            served_model=str(served))
