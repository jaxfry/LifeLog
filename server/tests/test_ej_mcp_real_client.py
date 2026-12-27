"""EJ: real MCP client over the wire (panel R18 proof debt).

Everything before this was in-process ASGI (httpx ASGITransport). Here
three separate processes meet over real sockets/pipes:

  seed subprocess  -> synthetic SQLite life (61 captures, 3 areas)
  uvicorn subprocess -> the actual server on 127.0.0.1:<ephemeral>
  eval subprocess  -> scripts/mcp_agent_eval.py run: owner login +
                      scoped grant mint over HTTP, then graded agent
                      tasks over Streamable HTTP *and* the stdio
                      bridge, revoke-mid-session on both transports.

Assertions are on the eval's JSON verdict: task success, walled
canaries, conformance probes (SSE GET 405, DELETE 405, bad protocol
version 400, outputSchema declared), and measured latency/token
fields being present and sane. Absolute latency is not asserted --
the shared VM's load makes that a flake generator; the numbers are
reported in megaloop/impl/EJ.md instead.
"""

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SERVER_DIR = Path(__file__).resolve().parents[1]
EVAL_SCRIPT = SERVER_DIR / "scripts" / "mcp_agent_eval.py"


def _load_eval_module():
    spec = importlib.util.spec_from_file_location("mcp_agent_eval", EVAL_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ej_token_estimator_and_payload_shape_units() -> None:
    module = _load_eval_module()
    tokens, method = module.estimate_tokens("hello world, this is a payload")
    assert tokens > 0
    assert method in {"tiktoken:cl100k_base", "chars/4"}
    shape = module.payload_shape(
        {"hits": [{"source_id": "x", "score": 0.5}], "total_returned": 1,
         "scope_coverage": {"includes_global": "linked_to_listed_areas_only"}})
    assert shape["total_returned"] == "number"
    assert shape["hits"][0]["source_id"] == "string"
    assert shape["scope_coverage"]["includes_global"] == "string"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_server(base_url: str, proc: subprocess.Popen, log: Path) -> None:
    deadline = time.time() + 120
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError(
                f"uvicorn exited {proc.returncode}:\n{log.read_text()[-3000:]}")
        try:
            urllib.request.urlopen(f"{base_url}/api/v1/mcp", timeout=2)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:  # up, and correctly refusing strangers
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise AssertionError(f"server never came up:\n{log.read_text()[-3000:]}")


@pytest.mark.integration
def test_ej_real_mcp_client_agent_tasks_over_http_and_stdio(tmp_path: Path) -> None:
    db = tmp_path / "ej.db"
    state = tmp_path / "ej-state.json"
    results_path = tmp_path / "ej-results.json"
    env = {
        **os.environ,
        "SECRET_KEY": "ej-test-local",
        "DEBUG": "true",
        "LIFELOG_BCRYPT_ROUNDS": "4",
        "REDIS_URL": "redis://127.0.0.1:6399",
        "DATABASE_URL": f"sqlite+aiosqlite:///{db}",
    }
    seed = subprocess.run(
        [sys.executable, str(EVAL_SCRIPT), "seed",
         "--db", str(db), "--state", str(state)],
        cwd=SERVER_DIR, env=env, capture_output=True, text=True, timeout=180)
    assert seed.returncode == 0, seed.stderr[-3000:]
    assert oct(state.stat().st_mode)[-3:] == "600"

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    log = tmp_path / "uvicorn.log"
    with log.open("w") as log_file:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=SERVER_DIR, env=env, stdout=log_file, stderr=subprocess.STDOUT)
        try:
            _wait_for_server(base_url, server, log)
            run = subprocess.run(
                [sys.executable, str(EVAL_SCRIPT), "run",
                 "--base-url", base_url, "--state", str(state),
                 "--repeat", "2", "--json-out", str(results_path)],
                cwd=SERVER_DIR, env=env, capture_output=True, text=True,
                timeout=300)
        finally:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
    assert run.returncode == 0, run.stdout + run.stderr[-3000:]
    # Secrets never reach the eval's stdout.
    assert "llg_" not in run.stdout
    assert json.loads(state.read_text())["password"] not in run.stdout

    results = json.loads(results_path.read_text())
    summary = results["summary"]
    assert summary["task_success_rate"] == 1.0
    # repeat=2: 4 http tasks x2 + write-denied + 2 stdio + revoke.
    assert summary["tasks_total"] == 12
    task_names = {(t["transport"], t["name"]) for t in results["tasks"]}
    assert ("http", "brief_recall") in task_names
    assert ("http", "whats_due") in task_names
    assert ("http", "search_then_inspect") in task_names
    assert ("http", "walled_search") in task_names
    assert ("stdio", "brief_recall") in task_names
    assert ("http+stdio", "revoke_mid_session") in task_names
    revoke = next(t for t in results["tasks"]
                  if t["name"] == "revoke_mid_session")
    assert revoke["checks"] == {
        "owner_revoke_204": True,
        "http_401_immediately": True,
        "stdio_unauthorized_immediately": True,
    }

    conformance = results["conformance"]
    for transport in ("http", "stdio"):
        init = conformance[f"{transport}_initialize"]
        assert init["status"] == 200
        # Client offered 2025-06-18; server negotiates down, not fails.
        assert init["negotiated_protocol"] == "2025-03-26"
        tools = conformance[f"{transport}_tools_list"]
        assert tools["all_have_input_schema"] is True
        assert tools["all_have_output_schema"] is True
        assert tools["write_tools_hidden_on_read_grant"] is True
    assert conformance["http_get_sse_stream_status"] == 405
    assert conformance["http_delete_session_status"] == 405
    assert conformance["http_bad_protocol_version_status"] == 400

    # Measured, not asserted-absolute: fields exist and are sane.
    assert summary["calls_total"] >= 20
    assert summary["call_latency_ms_median"] > 0
    assert summary["response_tokens_wire_total"] > 0
    assert summary["response_tokens_structured_total"] > 0
    # Wire carries text+structured duplication, so it must cost more
    # than structuredContent alone -- the EJ token finding, pinned.
    assert (summary["response_tokens_wire_total"]
            > summary["response_tokens_structured_total"])
    assert summary["token_method"] in {"tiktoken:cl100k_base", "chars/4"}
    for shape_name in ("lifelog_context_brief", "lifelog_commitments",
                       "lifelog_search", "lifelog_inspect_evidence"):
        assert shape_name in results["payload_shapes"]
