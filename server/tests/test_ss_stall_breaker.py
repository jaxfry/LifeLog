"""SS stall breaker: c38 day-0 hang regression.

A stalling provider must not burn a whole tick/cell one 75s
timeout at a time, and a timed-out helper must not be left
running as an orphan. Pre-fix: every call below stalls to its
timeout (6 x 0.5s) and the helper processes survive. Post-fix:
the breaker opens after 2 consecutive timeouts, later calls
abstain immediately, and no helper process is left alive.
Mock helper only -- no network, no key.
"""

import asyncio
import os
import time

import pytest

from app.services.fireworks_client import (
    FireworksConfig,
    FireworksHelperModelClient,
    reset_breaker,
)
from app.services.model_layer import EvidencePacket, ModelUnavailable


def _packet():
    return EvidencePacket(scope_subject_id=None, items=[],
                          candidates=[], corrections=[], excluded={})


def _stalling_helper(tmp_path):
    pid_file = tmp_path / "pids.txt"
    script = tmp_path / "chat.py"
    script.write_text(
        "import os, time\n"
        f"open({str(pid_file)!r}, 'a').write(str(os.getpid()) + '\\n')\n"
        "time.sleep(30)\n"
        "print('{}')\n")
    return script, pid_file


@pytest.fixture(autouse=True)
def _reset():
    reset_breaker()
    yield
    reset_breaker()


@pytest.mark.asyncio
async def test_stall_breaker_bounds_tick_and_kills_orphans(tmp_path):
    script, pid_file = _stalling_helper(tmp_path)
    config = FireworksConfig(
        helper_path=str(script), timeout_seconds=0.5,
        breaker_threshold=2, breaker_cooldown_seconds=60.0)
    started = time.monotonic()
    errors = []
    for _ in range(6):
        # Fresh client per call, like the lane callers.
        client = FireworksHelperModelClient(config)
        with pytest.raises(ModelUnavailable) as caught:
            await client.complete(_packet(), prompt="synthetic")
        errors.append(str(caught.value))
    elapsed = time.monotonic() - started
    # 2 stalls x 0.5s + 4 instant abstentions, not 6 stalls.
    assert elapsed < 2.5, f"tick not bounded: {elapsed:.1f}s"
    assert "timed out" in errors[0] and "timed out" in errors[1]
    assert all("stall breaker open" in e for e in errors[2:])
    # Only the 2 probe helpers ever spawned, and both are dead.
    pids = [int(p) for p in pid_file.read_text().split()]
    assert len(pids) == 2
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.asyncio
async def test_breaker_probe_after_cooldown_closes_on_success(tmp_path):
    script, _ = _stalling_helper(tmp_path)
    config = FireworksConfig(
        helper_path=str(script), timeout_seconds=0.3,
        breaker_threshold=1, breaker_cooldown_seconds=0.4)
    with pytest.raises(ModelUnavailable, match="timed out"):
        await FireworksHelperModelClient(config).complete(
            _packet(), prompt="x")
    with pytest.raises(ModelUnavailable, match="stall breaker open"):
        await FireworksHelperModelClient(config).complete(
            _packet(), prompt="x")
    await asyncio.sleep(0.45)
    # Helper now answers: probe succeeds and closes the circuit.
    script.write_text(
        "import json\n"
        "print(json.dumps({'served_model': "
        "'deepseek-v4p1-flash-1214', 'content': '{}', "
        "'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}))\n")
    resp = await FireworksHelperModelClient(config).complete(
        _packet(), prompt="x")
    assert resp.raw_text == "{}"
    resp = await FireworksHelperModelClient(config).complete(
        _packet(), prompt="x")
    assert resp.raw_text == "{}"
