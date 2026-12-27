"""Extension execution boundary (AY, R06 blocker 1).

Extensions are untrusted code. They NEVER run in the server/worker
process again: every normalize/poll/lookup call spawns a short-lived
subprocess (``_sandbox_child.py``, ``python -I``) with

- a scrubbed environment — no DATABASE_URL, SECRET_KEY, source-secret
  key, provider keys, or any other ambient credential; only locale/TZ/
  CA-bundle/proxy plumbing survives,
- no inherited file descriptors (DB/Redis sockets stay in the parent),
- a throwaway cwd/HOME/TMPDIR, CPU/file-size/fd rlimits, a wall-clock
  timeout with process-group kill, and a capped result channel,
- exactly the arguments for this one call: a poller receives only its
  own connection's config+secrets (capability-scoped further by the
  manifest's optional ``secret_keys`` in extension_runtime), a
  normalizer receives only the payload it is normalizing.

CE mitigations on top of AY: long-lived credentials (refresh_token /
client_secret) never cross into the sandbox (extension_runtime strips
them even if declared; bundled manifests declare secret_keys, [] =
none), proxy credentials are stripped from the child environment,
the child runs with umask 077 and an address-space rlimit, and
normalizers get no proxy environment at all (they need no network).

Honest residual: same uid, so a hostile extension can still read files
the server user can read (e.g. a local .env / SQLite DB) and use the
network directly. Process isolation removes ambient in-memory
secrets, other connections' decrypted secrets, long-lived
credentials, and DB-session access; it is not a filesystem/network
jail. Deployments that install third-party extensions should run the
worker as a dedicated user / container -- that remains the structural
fix, and no in-process trick substitutes for it.
"""

import asyncio
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from typing import Any

from app.loader.contracts import PollEnvelope, PollResult
from lifelog_sdk.contracts import PollPage

# Define extensions directory relative to this file
# server/app/loader/runner.py -> server/extensions
EXTENSIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../extensions"))
_SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
_CHILD = os.path.join(os.path.dirname(__file__), "_sandbox_child.py")
_EXTENSION_ID = re.compile(r"^[a-z0-9]+(?:\.[a-z0-9_-]+)+$")
# Environment plumbing an extension may legitimately need. Everything
# else — every credential the server holds — is withheld by default.
_ENV_ALLOWLIST = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
)
_MAX_INPUT_BYTES = 32 * 1024 * 1024
_MAX_RESULT_BYTES = 32 * 1024 * 1024


class ExtensionSandboxError(RuntimeError):
    """Extension failed, timed out, or violated the sandbox protocol."""


def _resolve_module_path(extension_id: str, filename: str) -> str:
    if not _EXTENSION_ID.match(extension_id or ""):
        raise ValueError(f"Invalid extension id {extension_id!r}")
    for root in (EXTENSIONS_DIR, os.path.join(os.getcwd(), "extensions")):
        root_abs = os.path.abspath(root)
        path = os.path.abspath(os.path.join(root_abs, extension_id, filename))
        if os.path.commonpath([root_abs, path]) != root_abs:
            continue
        if os.path.exists(path):
            return path
    raise FileNotFoundError(
        f"Extension module not found for {extension_id}/{filename}")


def _load_extension_module(extension_id: str, filename: str):
    """TEST-ONLY in-process loader. Runtime paths must not call this:
    it executes extension code with ambient server state."""
    extension_path = _resolve_module_path(extension_id, filename)
    module_name = f"extensions.{extension_id}.{filename.removesuffix('.py')}"
    spec = importlib.util.spec_from_file_location(module_name, extension_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load {extension_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _timeout(default: float) -> float:
    raw = os.environ.get("LIFELOG_EXTENSION_TIMEOUT_SECONDS")
    try:
        return max(1.0, min(float(raw), 900.0)) if raw else default
    except ValueError:
        return default


def _preexec(timeout: float):  # POSIX only; parent checks os.name
    import resource

    def apply() -> None:
        os.setsid()
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CPU, (int(timeout) + 5,) * 2)
        resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        # Address-space cap (CE): a hostile/buggy extension cannot
        # OOM the host. 2 GiB default, env-tunable, floor 256 MiB.
        try:
            mem_mb = int(os.environ.get(
                "LIFELOG_EXTENSION_MEMORY_MB", "2048"))
        except ValueError:
            mem_mb = 2048
        mem = max(256, mem_mb) * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))

    return apply


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


_PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")


def _strip_proxy_credentials(value: str) -> str:
    """Proxy env may embed user:pass@ credentials; the extension may
    use the proxy endpoint but must never learn the credential."""
    from urllib.parse import urlsplit, urlunsplit

    try:
        parts = urlsplit(value if "://" in value else f"//{value}")
    except ValueError:
        return value
    if not parts.username and not parts.password:
        return value
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, ""))


def _run_sandboxed(
    extension_id: str, filename: str, function: str,
    args: list[Any], *, timeout: float, require_async: bool = False,
    network: bool = True,
) -> Any:
    module_path = _resolve_module_path(extension_id, filename)
    request = json.dumps({
        "extension_id": extension_id, "module_path": module_path,
        "function": function, "args": args, "require_async": require_async,
    }, default=str).encode()
    if len(request) > _MAX_INPUT_BYTES:
        raise ExtensionSandboxError(
            f"Extension {extension_id} input exceeds {_MAX_INPUT_BYTES} bytes")
    timeout = _timeout(timeout)
    with tempfile.TemporaryDirectory(prefix="lifelog-ext-") as sandbox_dir:
        env = {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}
        for key in _PROXY_KEYS:
            if key in env:
                if network:
                    env[key] = _strip_proxy_credentials(env[key])
                else:
                    # Normalizers transform a payload; they need no
                    # network plumbing at all (CE).
                    del env[key]
        env.update({
            "HOME": sandbox_dir, "TMPDIR": sandbox_dir,
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        })
        result_path = os.path.join(sandbox_dir, "result.json")
        stderr_path = os.path.join(sandbox_dir, "stderr.log")
        with open(result_path, "wb") as result_file, \
                open(stderr_path, "wb") as stderr_file, \
                open(os.devnull, "wb") as devnull:
            # Child writes its protocol result to the passed fd (result
            # file); extension stdout is discarded, stderr kept (capped
            # by RLIMIT_FSIZE) only to explain a protocol failure.
            proc = subprocess.Popen(
                [sys.executable, "-I", _CHILD, _SERVER_DIR,
                 str(result_file.fileno())],
                stdin=subprocess.PIPE, stdout=devnull, stderr=stderr_file,
                cwd=sandbox_dir, env=env, close_fds=True,
                pass_fds=(result_file.fileno(),),
                preexec_fn=_preexec(timeout) if os.name == "posix" else None,
            )
            try:
                proc.communicate(request, timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                raise ExtensionSandboxError(
                    f"Extension {extension_id} {function} timed out "
                    f"after {timeout:g}s and was killed") from None
        if os.path.getsize(result_path) > _MAX_RESULT_BYTES:
            raise ExtensionSandboxError(
                f"Extension {extension_id} result exceeds "
                f"{_MAX_RESULT_BYTES} bytes")
        with open(result_path, "rb") as handle:
            raw = handle.read()
        if not raw:
            with open(stderr_path, "rb") as handle:
                tail = handle.read()[-500:].decode("utf-8", "replace")
            raise ExtensionSandboxError(
                f"Extension {extension_id} {function} exited "
                f"{proc.returncode} without a result: {tail.strip()}")
        try:
            payload = json.loads(raw)
        except ValueError:
            raise ExtensionSandboxError(
                f"Extension {extension_id} returned a malformed result") from None
    if not payload.get("ok"):
        error_type = payload.get("error_type", "Error")
        message = payload.get("error", "")
        if error_type == "AttributeError":
            raise AttributeError(message)
        if error_type == "ValueError":
            raise ValueError(message)
        if error_type == "FileNotFoundError":
            raise FileNotFoundError(message)
        # SDK error semantics survive the process boundary: the
        # runtime branches on ConnectorAuthError (reconnect surface)
        # and rate-limit handling reads retry_after_seconds.
        from lifelog_sdk.connectors import (
            ConnectorAuthError,
            ConnectorConfigError,
            ConnectorRateLimited,
        )
        from lifelog_sdk.provenance import ProvenanceError

        sdk_errors = {
            "ConnectorConfigError": ConnectorConfigError,
            "ConnectorAuthError": ConnectorAuthError,
            "ProvenanceError": ProvenanceError,
        }
        if error_type in sdk_errors:
            raise sdk_errors[error_type](message)
        if error_type == "ConnectorRateLimited":
            raise ConnectorRateLimited(payload.get("retry_after_seconds"))
        raise ExtensionSandboxError(f"{error_type}: {message}")
    return payload.get("result")


def run_normalization(extension_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize one payload in the sandbox; no secrets are passed."""
    result = _run_sandboxed(
        extension_id, "processor.py", "normalize", [payload], timeout=30,
        network=False)
    if not isinstance(result, list):
        raise ExtensionSandboxError(
            f"Extension {extension_id} normalize must return a list")
    return result


async def run_poller(extension_id: str, config: dict[str, Any]) -> PollResult:
    """Poll one connection in the sandbox (only its config+secrets)."""
    result = await asyncio.to_thread(
        _run_sandboxed, extension_id, "poller.py", "poll", [config],
        timeout=120)
    if isinstance(result, list):
        # API v1 compatibility: a list is append-only and has no checkpoint.
        return PollResult(
            records=[
                PollEnvelope.model_validate(
                    item if "payload" in item else {"payload": item}
                )
                for item in result
            ]
        )
    if isinstance(result, PollPage):  # unreachable via JSON; kept for shape
        result = result.model_dump()
    return PollResult.model_validate(result)


async def run_lookup(extension_id: str, config: dict[str, Any], request: dict[str, Any]) -> list[dict[str, Any]]:
    """Narrow async lookup in the sandbox. No module path or executable
    code is accepted from the agent or source text; adapters return
    evidence, never commands or permission changes."""
    result = await asyncio.to_thread(
        _run_sandboxed, extension_id, "research.py", "lookup",
        [config, request], timeout=60, require_async=True)
    if not isinstance(result, list):
        raise ExtensionSandboxError(
            f"Extension {extension_id} lookup must return a list")
    return result
