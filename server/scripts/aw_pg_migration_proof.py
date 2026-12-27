"""AW proof debt 1: migration 058 chain + downgrade + data-bearing, on real PG.

Spins an ephemeral PostgreSQL (via the ``pgserver`` pip package, which
bundles PG binaries + pgvector) unless AW_PG_URL is set, then:

  1. alembic upgrade 057           (full chain from empty, 60 revisions)
  2. seed data-bearing rows        (users/devices/refresh_tokens/raw_logs,
                                    incl. multi-extension device history,
                                    a no-history device, duplicate ext rows)
  3. alembic upgrade head          (058) and assert backfill/defaults/types
  4. alembic downgrade 057         and assert columns gone, rows intact
  5. alembic upgrade head          again; backfill re-derived from history
  6. alembic downgrade base        (full chain down) — reported, not fatal
                                    to steps 1-5 if a legacy revision's
                                    downgrade is broken; see JSON output.

Usage (from server/):
    uv pip install pgserver   # only if no AW_PG_URL
    python scripts/aw_pg_migration_proof.py
    AW_PG_URL=postgresql://user:pass@host:5432/throwaway_db \
        python scripts/aw_pg_migration_proof.py

Prints a JSON summary; exit 0 iff steps 1-5 pass. Synthetic data only;
the database must be throwaway (it is migrated to base at the end).
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent
RESULTS: dict = {"steps": {}, "assertions": []}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS["assertions"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        raise AssertionError(name)


def alembic(url_async: str, *args: str) -> tuple[int, float, str]:
    env = {**os.environ, "DATABASE_URL": url_async,
           "SECRET_KEY": os.environ.get("SECRET_KEY", "aw-proof-not-prod")}
    started = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=SERVER_DIR, env=env, capture_output=True, text=True)
    elapsed = time.monotonic() - started
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
    print(f"$ alembic {' '.join(args)} -> rc={proc.returncode} "
          f"{elapsed:.1f}s | {' / '.join(tail)}")
    return proc.returncode, elapsed, proc.stdout + proc.stderr


async def seed_and_verify(url: str, phase: str, ids: dict) -> None:
    import asyncpg

    conn = await asyncpg.connect(url)
    try:
        if phase == "seed":
            await conn.execute(
                "INSERT INTO users (id, username, hashed_password, is_active,"
                " is_superuser, created_at, updated_at) VALUES"
                " ($1,'aw_alice','x',true,false,now(),now()),"
                " ($2,'aw_bob','x',true,false,now(),now())",
                ids["alice"], ids["bob"])
            for dev, owner in (("aw-dev-multi", ids["alice"]),
                               ("aw-dev-single", ids["alice"]),
                               ("aw-dev-none", ids["bob"])):
                await conn.execute(
                    "INSERT INTO devices (id, user_id, api_key_hash, is_active,"
                    " is_primary_alert_device, alerts_opt_in, created_at,"
                    " updated_at) VALUES ($1,$2,'h',true,false,false,now(),now())",
                    dev, owner)
            await conn.execute(
                "INSERT INTO refresh_tokens (id, user_id, token_hash,"
                " expires_at, revoked, created_at) VALUES"
                " ($1,$2,'th1',now()+interval '7 days',false,now()),"
                " ($3,$2,'th2',now()+interval '7 days',true,now())",
                uuid.uuid4(), ids["alice"], uuid.uuid4())
            # multi: two extensions, one duplicated; single: one; none: no rows
            for dev, ext in (("aw-dev-multi", "ext-zeta"),
                             ("aw-dev-multi", "ext-alpha"),
                             ("aw-dev-multi", "ext-alpha"),
                             ("aw-dev-single", "ext-alpha")):
                await conn.execute(
                    "INSERT INTO raw_logs (id, owner_user_id, ingest_key,"
                    " device_id, extension_id, payload, payload_hash,"
                    " received_at, processing_status, update_policy) VALUES"
                    " ($1,$2,$3,$4,$5,'{}'::jsonb,$6,now(),'pending','append')",
                    uuid.uuid4(), ids["alice"], uuid.uuid4().hex, dev, ext,
                    uuid.uuid4().hex)
            n = await conn.fetchval("SELECT count(*) FROM raw_logs")
            check("seed raw_logs", n == 4, f"rows={n}")

        elif phase in ("verify058", "verify058_again"):
            rows = await conn.fetch(
                "SELECT username, token_version FROM users ORDER BY username")
            check(f"{phase} token_version default 0",
                  [r["token_version"] for r in rows] == [0, 0], str(rows))
            reasons = await conn.fetch(
                "SELECT revoked_reason FROM refresh_tokens")
            check(f"{phase} revoked_reason null on existing rows",
                  all(r["revoked_reason"] is None for r in reasons)
                  and len(reasons) == 2)
            devs = {r["id"]: json.loads(r["allowed_extension_ids"])
                    if isinstance(r["allowed_extension_ids"], str)
                    else r["allowed_extension_ids"]
                    for r in await conn.fetch(
                        "SELECT id, allowed_extension_ids FROM devices")}
            check(f"{phase} multi backfill sorted+deduped",
                  devs.get("aw-dev-multi") == ["ext-alpha", "ext-zeta"],
                  str(devs))
            check(f"{phase} single backfill",
                  devs.get("aw-dev-single") == ["ext-alpha"])
            check(f"{phase} no-history device stays unbound []",
                  devs.get("aw-dev-none") == [])
            dtype = await conn.fetchval(
                "SELECT data_type FROM information_schema.columns WHERE"
                " table_name='devices' AND column_name='allowed_extension_ids'")
            check(f"{phase} allowed_extension_ids is jsonb on PG",
                  dtype == "jsonb", f"data_type={dtype}")
            # server_default applies to post-upgrade inserts too
            await conn.execute(
                "INSERT INTO devices (id, user_id, api_key_hash, is_active,"
                " is_primary_alert_device, alerts_opt_in, created_at,"
                " updated_at) VALUES ('aw-dev-new',$1,'h',true,false,false,"
                "now(),now()) ON CONFLICT (id) DO NOTHING", ids["bob"])
            new_dev = await conn.fetchval(
                "SELECT allowed_extension_ids::text FROM devices"
                " WHERE id='aw-dev-new'")
            check(f"{phase} new device server_default []",
                  json.loads(new_dev) == [], new_dev)
            ver = await conn.fetchval("SELECT version_num FROM alembic_version")
            # Head moved to 061 (CX recovery codes) at
            # integration-16; the 058/059/060 assertions above still
            # run against the 061 head.
            check(f"{phase} alembic head is 061", ver == "061", ver)
            rc_cols = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE"
                " table_name='recovery_codes'")}
            check(f"{phase} 061 recovery_codes table present",
                  {"id", "user_id", "code_hash", "used_at"} <= rc_cols,
                  str(sorted(rc_cols)))
            push_cols = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE"
                " table_name='devices'")}
            check(f"{phase} 060 device push columns present",
                  {"push_token", "push_environment", "push_bundle_id",
                   "push_updated_at"} <= push_cols,
                  str(sorted(push_cols)))
            tag_cols = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE"
                " table_name IN ('memory_claims','memory_readings',"
                "'open_loops','search_documents')")}
            check(f"{phase} 059 derived-tag columns present",
                  {"subject_id", "subject_kind"} <= tag_cols,
                  str(sorted(tag_cols)))

        elif phase == "verify057":
            cols = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE"
                " table_name IN ('users','devices','refresh_tokens')")}
            rc_table = await conn.fetchval(
                "SELECT to_regclass('recovery_codes')::text")
            check("downgrade drops 061 recovery_codes table",
                  rc_table is None, str(rc_table))
            check("downgrade drops 058 columns",
                  not ({"token_version", "allowed_extension_ids",
                        "revoked_reason", "push_token"} & cols))
            counts = {t: await conn.fetchval(f"SELECT count(*) FROM {t}")
                      for t in ("users", "devices", "refresh_tokens",
                                "raw_logs")}
            check("downgrade keeps data rows",
                  counts == {"users": 2, "devices": 4, "refresh_tokens": 2,
                             "raw_logs": 4}, str(counts))
            ver = await conn.fetchval("SELECT version_num FROM alembic_version")
            check("downgrade lands on 057", ver == "057", ver)
    finally:
        await conn.close()


def main() -> int:
    url = os.environ.get("AW_PG_URL")
    server = None
    if not url:
        try:
            import pgserver
        except ImportError:
            print("BLOCKER: no AW_PG_URL and pgserver not installed "
                  "(pip install pgserver, or set AW_PG_URL to a throwaway PG)")
            return 2
        data_dir = tempfile.mkdtemp(prefix="aw-pg-")
        server = pgserver.get_server(data_dir)
        url = server.get_uri()  # postgresql://postgres:@/postgres?host=<dir>
        RESULTS["pg"] = f"ephemeral pgserver at {data_dir}"
    else:
        RESULTS["pg"] = "AW_PG_URL (operator-supplied throwaway)"
    url_async = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    ids = {"alice": uuid.uuid4(), "bob": uuid.uuid4()}
    try:
        rc, secs, _ = alembic(url_async, "upgrade", "057")
        RESULTS["steps"]["upgrade_057_from_empty"] = {"rc": rc, "seconds": round(secs, 1)}
        check("chain upgrade empty->057", rc == 0)
        asyncio.run(seed_and_verify(url, "seed", ids))
        rc, secs, _ = alembic(url_async, "upgrade", "head")
        RESULTS["steps"]["upgrade_058"] = {"rc": rc, "seconds": round(secs, 1)}
        check("upgrade 057->058 head", rc == 0)
        asyncio.run(seed_and_verify(url, "verify058", ids))
        rc, secs, _ = alembic(url_async, "downgrade", "057")
        RESULTS["steps"]["downgrade_057"] = {"rc": rc, "seconds": round(secs, 1)}
        check("downgrade 058->057", rc == 0)
        asyncio.run(seed_and_verify(url, "verify057", ids))
        rc, secs, _ = alembic(url_async, "upgrade", "head")
        RESULTS["steps"]["reupgrade_058"] = {"rc": rc, "seconds": round(secs, 1)}
        check("re-upgrade 057->058", rc == 0)
        asyncio.run(seed_and_verify(url, "verify058_again", ids))
        rc, secs, out = alembic(url_async, "downgrade", "base")
        RESULTS["steps"]["downgrade_base"] = {
            "rc": rc, "seconds": round(secs, 1),
            "tail": out.strip().splitlines()[-5:]}
        print(f"full-chain downgrade to base rc={rc} (reported, see JSON)")
    except AssertionError as exc:
        RESULTS["failed"] = str(exc)
        print(json.dumps(RESULTS, indent=2, default=str))
        return 1
    finally:
        if server is not None:
            server.cleanup()
    RESULTS["passed"] = all(a["ok"] for a in RESULTS["assertions"])
    out = os.environ.get("AW_PG_OUT")
    if out:
        Path(out).write_text(json.dumps(RESULTS, indent=2, default=str))
    print(json.dumps(RESULTS, indent=2, default=str))
    return 0 if RESULTS["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
