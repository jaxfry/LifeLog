"""One-command deploy + boot check for the LifeLog proving run.

Usage (from the repo root, stdlib only — no uv/docker required for `check`):

    python3 scripts/proving.py check            # boot a throwaway copy, probe it, tear down
    python3 scripts/proving.py check --mode docker   # pilot compose stack instead
    python3 scripts/proving.py up               # deploy: pilot stack if set up, else local API
    python3 scripts/proving.py up --mode local --port 8000

`check` answers "does this checkout actually boot and serve the core loop
seams?" in one command. Two modes:

- docker: the real pilot stack (compose.pilot.yml: pgvector + Redis +
  Alembic migrate + API + ARQ worker + built web). Requires Docker and an
  existing `.pilot/config.env` + `.pilot/login.json` (see
  docs/PILOT_QUICKSTART.md). Probes web + API health, login, processing
  health, Inbox, grant -> brief -> revoke -> 401, and account export.
  Leaves the stack running (it is your pilot); stop it with pilot.py.
- local: no Docker. Boots the real FastAPI app on a throwaway SQLite DB
  with the same probes. Honest limits: schema comes from SQLModel
  `create_all` (Alembic migrations are Postgres-only and are NOT verified
  here), there is no Redis/worker/web/iOS, so `/health/ready` reports
  `degraded` (redis unreachable) while database+storage are ok, and photo
  reading is unconfigured unless VISION_MODEL + a provider key are in the
  environment. This proves the API boots and the grant/brief/revoke/export
  seams work; it does not prove migrations, the worker, or phone sync.
  The real-device run (docs/PROVING_RUN.md) uses the docker pilot.

Interpreter discovery for local mode: $LIFELOG_PYTHON, then
server/.venv/bin/python, then python3 if it can import the server deps.
If none works, the exact install commands are printed and check fails.
"""

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"

RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))
    return ok


STEP_UP_HEADER = "X-LifeLog-Step-Up-Password"


def http(method: str, url: str, *, token: str | None = None,
         json_body: dict | None = None, form: dict | None = None,
         headers: dict | None = None,
         timeout: float = 15) -> tuple[int, bytes]:
    data = None
    headers = dict(headers or {})
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except OSError as exc:
        return 0, str(exc).encode()


def probe_core(base: str, username: str, password: str, *,
               expect_ready: str) -> None:
    """The seam probes shared by both modes. base = http://host:port/api/v1"""
    code, body = http("GET", f"{base}/health")
    record("GET /health", code == 200 and b'"ok"' in body, f"HTTP {code}")

    code, body = http("GET", f"{base}/health/ready")
    try:
        ready = json.loads(body)
    except ValueError:
        ready = {}
    if expect_ready == "ready":
        ok = code == 200 and ready.get("status") == "ready"
    else:  # local: redis absent by design; db+storage must be ok
        # low_space = writable but <5GB free (e.g. tmpfs): an environment
        # fact, not a boot failure. unwritable still fails.
        ok = (ready.get("database") == "ok"
              and (ready.get("storage") or {}).get("writable") is True)
    record("GET /health/ready", ok,
           f"HTTP {code} status={ready.get('status')} db={ready.get('database')} "
           f"redis={ready.get('redis')} storage={(ready.get('storage') or {}).get('status')}")

    code, body = http("POST", f"{base}/token",
                      form={"username": username, "password": password})
    token = ""
    if code == 200:
        token = json.loads(body).get("access_token", "")
    if not record("POST /token (owner login)", bool(token), f"HTTP {code}"):
        return

    code, body = http("GET", f"{base}/health/processing", token=token)
    health = json.loads(body) if code == 200 else {}
    record("GET /health/processing", code == 200,
           f"photo_reading_available={health.get('photo_reading_available')} "
           f"llm_configured={health.get('llm_configured')} "
           f"stuck={health.get('stuck_capture_count')}")
    if not health.get("photo_reading_available"):
        print("      note: no vision model/tesseract — board photos will fail "
              "loudly in the Inbox until VISION_MODEL + provider key are set")

    code, body = http("GET", f"{base}/inbox?status=pending", token=token)
    record("GET /inbox?status=pending", code == 200 and isinstance(json.loads(body), list),
           f"HTTP {code}")

    # Whole-life grants and full export require step-up password
    # confirmation (stolen session token alone must not mint either).
    step_up = {STEP_UP_HEADER: password}
    code, body = http("POST", f"{base}/clients/grants", token=token,
                      headers=step_up, json_body={
        "name": "proving-check", "capabilities": ["read"], "scope_all_areas": True})
    grant = json.loads(body) if code == 201 else {}
    grant_id = (grant.get("grant") or {}).get("id", "")
    grant_token = grant.get("token", "")
    if not record("POST /clients/grants", bool(grant_id and grant_token), f"HTTP {code}"):
        return

    code, body = http("GET", f"{base}/clients/brief?mode=compact&max_chars=500",
                      token=grant_token)
    brief = json.loads(body) if code == 200 else {}
    record("GET /clients/brief (compact, grant token)",
           code == 200 and "open_commitments" in brief and "pending_inbox_count" in brief,
           f"HTTP {code} pending_inbox_count={brief.get('pending_inbox_count')}")

    code, _ = http("DELETE", f"{base}/clients/grants/{grant_id}", token=token)
    record("DELETE /clients/grants/{id} (revoke)", code == 204, f"HTTP {code}")
    code, _ = http("GET", f"{base}/clients/brief?mode=compact", token=grant_token)
    record("revoked grant is refused immediately", code == 401, f"HTTP {code}")

    # Recall abstention: no record exists for this in a fresh account,
    # so the voice surface must abstain plainly, never invent.
    code, body = http("POST", f"{base}/voice/ask", token=token, json_body={
        "question": "When is my dentist appointment with Dr. Zqxwv?"})
    try:
        answer = json.loads(body)
    except ValueError:
        answer = {}
    spoken = str(answer.get("spoken_text") or answer.get("answer") or answer)
    record("POST /voice/ask abstains on no-record question",
           code == 200 and "don't have a record" in spoken.casefold(),
           f"HTTP {code} {spoken[:80]!r}")

    # Ratification surface reachable (empty is fine on a fresh account;
    # silence/defer deciding nothing is covered by lane tests).
    code, body = http("GET", f"{base}/inference/structures", token=token)
    record("GET /inference/structures (ratify cards surface)",
           code == 200, f"HTTP {code}")

    # Push/reminder ledger reachable (phone sync itself is device-only).
    code, body = http("GET", f"{base}/notifications/ledger", token=token)
    record("GET /notifications/ledger", code == 200, f"HTTP {code}")

    # Forget: create a synthetic commitment, forget it, confirm gone.
    code, body = http("POST", f"{base}/commitments", token=token, json_body={
        "title": "proving-check forget-me zqxwv"})
    cid = (json.loads(body) or {}).get("id") if code == 201 else None
    forgot = False
    if cid:
        dcode, _ = http("DELETE", f"{base}/commitments/{cid}", token=token)
        gcode, _ = http("GET", f"{base}/commitments/{cid}", token=token)
        forgot = dcode == 200 and gcode == 404
    record("forget commitment (create -> DELETE -> 404)", forgot,
           f"create HTTP {code}")

    # CE: export is encrypted by default; proving exercises that
    # path (passphrase header -> .llenc container), never plaintext.
    code, body = http("GET", f"{base}/account/export", token=token,
                      headers={**step_up,
                               "X-LifeLog-Export-Passphrase":
                                   "proving-export-passphrase"})
    record("GET /account/export (encrypted .llenc by default)",
           code == 200 and body.startswith(b"LLENC1\n"),
           f"HTTP {code} {len(body)} bytes")


def find_python() -> str | None:
    candidates = [os.environ.get("LIFELOG_PYTHON"),
                  str(SERVER / ".venv" / "bin" / "python"),
                  shutil.which("python3"), sys.executable]
    for cand in candidates:
        if not cand or not Path(cand).exists():
            continue
        probe = subprocess.run(
            [cand, "-c", "import fastapi, uvicorn, sqlmodel, aiosqlite"],
            capture_output=True, check=False)
        if probe.returncode == 0:
            return cand
    return None


SCHEMA_BOOTSTRAP = """
import sqlalchemy.dialects.sqlite as _sq
_c = _sq.base.SQLiteTypeCompiler
_c.visit_JSONB = _c.visit_JSON
try:
    from pgvector.sqlalchemy import Vector  # noqa: F401
    _c.visit_VECTOR = _c.visit_JSON
except ImportError:
    pass
import app.main  # noqa: F401  (registers every model)
from sqlalchemy import create_engine
from sqlmodel import SQLModel
import os
engine = create_engine("sqlite:///" + os.environ["PROVING_DB_PATH"])
SQLModel.metadata.create_all(engine)
print(f"schema: {len(SQLModel.metadata.tables)} tables (create_all, not Alembic)")
"""


def local_env(state: Path, secret: str) -> dict:
    env = dict(os.environ)
    env.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{state / 'lifelog.db'}",
        "PROVING_DB_PATH": str(state / "lifelog.db"),
        "SECRET_KEY": secret,
        "DEBUG": "true",
        # Nothing listens here in local mode: lifespan disables the ARQ pool
        # and /health/ready reports redis unreachable (expected, printed).
        "REDIS_URL": "redis://127.0.0.1:6399/0",
        "PYTHONPATH": str(SERVER),
        "ALLOWED_HOSTS": "127.0.0.1,localhost,testserver",
        "PYTHONUNBUFFERED": "1",
    })
    return env


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def boot_local(python: str, state: Path, port: int, *,
               username: str, password: str, secret: str) -> subprocess.Popen | None:
    """Create schema + account (first boot), then start uvicorn. Returns proc."""
    state.mkdir(parents=True, exist_ok=True)
    (state / "storage" / "uploads").mkdir(parents=True, exist_ok=True)
    env = local_env(state, secret)
    if not (state / "lifelog.db").exists():
        schema = subprocess.run([python, "-c", SCHEMA_BOOTSTRAP], cwd=state,
                                env=env, capture_output=True, text=True, check=False)
        if not record("local schema bootstrap", schema.returncode == 0,
                      (schema.stdout or schema.stderr).strip().splitlines()[-1]
                      if (schema.stdout or schema.stderr).strip() else ""):
            print(schema.stderr[-2000:])
            return None
        account = subprocess.run(
            [python, "-m", "scripts.pilot_account"], cwd=state, env=env,
            input=json.dumps({"username": username, "password": password}), check=False,
            capture_output=True, text=True)
        if not record("local owner account (scripts.pilot_account)",
                      account.returncode == 0,
                      (account.stdout or account.stderr).strip().splitlines()[-1]
                      if (account.stdout or account.stderr).strip() else ""):
            print(account.stderr[-2000:])
            return None
    log = (state / "server.log").open("ab")
    proc = subprocess.Popen(
        [python, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=state, env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 180  # heavy imports; slow/shared machines need room
    while time.time() < deadline:
        if proc.poll() is not None:
            record("uvicorn boot", False, f"exited {proc.returncode}; see {state}/server.log")
            return None
        code, _ = http("GET", f"http://127.0.0.1:{port}/api/v1/health", timeout=2)
        if code == 200:
            record("uvicorn boot", True, f"http://127.0.0.1:{port}")
            return proc
        time.sleep(0.5)
    record("uvicorn boot", False, f"no /health within 180s; see {state}/server.log")
    proc.terminate()
    return None


def check_local(keep: bool) -> int:
    python = find_python()
    if not record("server interpreter with deps", python is not None,
                  python or "none found"):
        print("      install: cd server && uv venv && "
              "uv pip install -r requirements.txt   (or set LIFELOG_PYTHON)")
        return 1
    state = Path(tempfile.mkdtemp(prefix="lifelog-proving-check-"))
    print(f"      throwaway state: {state}")
    password = secrets.token_urlsafe(18)
    proc = boot_local(python, state, free_port(), username="proving",
                      password=password, secret=secrets.token_hex(32))
    if proc is None:
        return 1
    port = int(proc.args[proc.args.index("--port") + 1])
    try:
        probe_core(f"http://127.0.0.1:{port}/api/v1", "proving", password,
                   expect_ready="degraded-ok")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    ok = all(ok for _, ok, _ in RESULTS)
    if keep or not ok:
        print(f"      kept state: {state}" + ("" if ok else " (kept because a check failed)"))
    else:
        shutil.rmtree(state, ignore_errors=True)
    return 0 if ok else 1


def pilot_ready() -> tuple[bool, str]:
    if not shutil.which("docker"):
        return False, "docker not on PATH"
    for name in ("config.env", "login.json"):
        if not (ROOT / ".pilot" / name).exists():
            return False, f".pilot/{name} missing (pilot not set up on this checkout)"
    return True, "docker + .pilot present"


def check_docker() -> int:
    ok, why = pilot_ready()
    if not record("pilot stack prerequisites", ok, why):
        print("      see docs/PILOT_QUICKSTART.md; or run: "
              "python3 scripts/proving.py check --mode local")
        return 1
    start = subprocess.run([sys.executable, str(ROOT / "scripts" / "pilot.py"), "start"],
                           cwd=ROOT, capture_output=True, text=True, check=False)
    if not record("pilot.py start (compose up --wait, incl. Alembic migrate)",
                  start.returncode == 0,
                  (start.stdout or start.stderr).strip().splitlines()[-1]
                  if (start.stdout or start.stderr).strip() else ""):
        print((start.stdout + start.stderr)[-3000:])
        return 1
    code, _ = http("GET", "http://127.0.0.1:18080/", timeout=10)
    record("web on http://127.0.0.1:18080", code == 200, f"HTTP {code}")
    creds = json.loads((ROOT / ".pilot" / "login.json").read_text())
    probe_core("http://127.0.0.1:8000/api/v1", creds["username"], creds["password"],
               expect_ready="ready")
    print("      pilot stack left running; stop with: "
          "uv run --no-project python scripts/pilot.py stop")
    return 0 if all(ok for _, ok, _ in RESULTS) else 1


def up_local(port: int) -> int:
    python = find_python()
    if python is None:
        print("No interpreter with server deps. Install:\n"
              "  cd server && uv venv && uv pip install -r requirements.txt")
        return 1
    state = ROOT / ".proving-local"
    state.mkdir(exist_ok=True)
    secret_file, login_file = state / "secret.txt", state / "LOGIN.txt"
    first = not (state / "lifelog.db").exists()
    if first:
        secret_file.write_text(secrets.token_hex(32) + "\n")
        secret_file.chmod(0o600)
        password = secrets.token_urlsafe(18)
        login_file.write_text(f"username: proving\npassword: {password}\n")
        login_file.chmod(0o600)
    else:
        password = dict(line.split(": ", 1) for line in
                        login_file.read_text().splitlines())["password"]
    proc = boot_local(python, state, port, username="proving", password=password,
                      secret=secret_file.read_text().strip())
    if proc is None:
        return 1
    print(f"LifeLog API (local, no worker/web): http://127.0.0.1:{port}/api/v1/health")
    print(f"Login: {login_file}   State: {state}   Ctrl-C to stop.")
    print("For the real-device run use the docker pilot (docs/PROVING_RUN.md).")
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
    return 0


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["check", "up"])
    parser.add_argument("--mode", choices=["auto", "docker", "local"], default="auto")
    parser.add_argument("--keep", action="store_true",
                        help="check/local: keep the throwaway state dir")
    parser.add_argument("--port", type=int, default=8000, help="up/local port")
    args = parser.parse_args()

    mode = args.mode
    if mode == "auto":
        ready, why = pilot_ready()
        mode = "docker" if ready else "local"
        print(f"mode: {mode} ({why})")
    if args.command == "check":
        rc = check_docker() if mode == "docker" else check_local(args.keep)
        passed = sum(ok for _, ok, _ in RESULTS)
        print(f"\n{'PASS' if rc == 0 else 'FAIL'}: {passed}/{len(RESULTS)} checks "
              f"({mode} mode)")
        return rc
    if mode == "docker":
        ok, why = pilot_ready()
        if not ok:
            print(f"Cannot deploy pilot stack: {why}\n"
                  "See docs/PILOT_QUICKSTART.md, or: "
                  "python3 scripts/proving.py up --mode local")
            return 1
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "pilot.py"), "start"],
            cwd=ROOT, check=False).returncode
    return up_local(args.port)


if __name__ == "__main__":
    raise SystemExit(main())
