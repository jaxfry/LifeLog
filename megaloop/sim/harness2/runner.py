#!/usr/bin/env python3
"""LifeLog harness2 runner (DESIGN §9.1/§9.8).

Cold start: account + device + source connections (sim extensions) +
kind-3 values only (timezone, quiet hours, push/reminder defaults, a
scope-all-areas brief grant). NO life areas, NO tags, NO hints — asserted
at Day 0 and recorded for the scorer. Any setup step naming a
project/person/routine is a sim bug.

One persona per process (fresh tmp SQLite, SimDateTime rebinding, ASGI
in-process, explicit drain ticks — copy-adapted from swarm-sim main_run).
Parent mode spawns children and aggregates.

Run:
  <server-venv>/python -m harness2.runner standard --days 30 --seed 42
  <server-venv>/python -m harness2.runner smoke
(from ~/workspace/lifelog/megaloop/sim/)
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness2 import arms as arms_mod, churn as churn_mod, clock, faults as faults_mod, model_on, recall_probes, renderers, score as score_mod, standins, world
from harness2.actor import Actor, STYLES as ACTOR_STYLES, UnmappedDecision, map_decision
from harness2.personas import PERSONAS

HERE = Path(__file__).resolve().parent
SIM_DIR = HERE.parent
DEFAULT_SERVER = Path.home() / "workspace/lifelog/experience/server"
START = date(2027, 1, 4)  # Monday


class Run:
    def __init__(self, args):
        self.args = args
        self.spec = PERSONAS[args.persona]
        self.tmp = tempfile.mkdtemp(prefix="lifelog-harness2-")
        self.client = None
        self.factory = None
        self.auth: dict = {}
        self.device_auth = {"X-API-Key": "sim-device-key"}
        self.grant_token = None
        self.errors: list[dict] = []
        self.briefs: list[dict] = []
        self.recall: list[dict] = []
        # FW confirmed-claim lifecycle evidence: every completed
        # step-up claim + undo, from actor-visible responses.
        self.claim_events: list[dict] = []
        self.pending_undos: list[dict] = []
        self.ingest_stats = collections.Counter()
        # GN per-phase wall profile (seconds by action kind):
        # c37 cells reported one wall number, so model vs DB vs
        # probe time had to be reconstructed from usage rows.
        self.timing: dict[str, float] = collections.defaultdict(float)
        self.timing_counts: collections.Counter = collections.Counter()
        self.admin_by_day: dict[str, float] = collections.defaultdict(float)
        self.snapshots: dict[str, dict] = {}
        self.standin = standins.Standin(
            args.profile, random.Random(world.sub_seed(args.seed, "ai", args.persona)))
        # ER: actor knows their own name(s) (persona privilege);
        # spec may declare own_names, else the account username.
        self.actor = Actor(
            args.actor,
            random.Random(world.sub_seed(args.seed, "persona",
                                         args.persona)),
            own_names=self.spec.get("own_names") or ["sim-persona"])
        # DQ model-on mode: off (OFF-BY-DEFAULT) | fake | cheap.
        self.model_on = getattr(args, "model_on", "off") or "off"
        # EI: smoke arm + ratification provenance. "harness" = DQ
        # behaviour (harness POSTs the bundle decision; labelled,
        # contaminating for an ignorer). "user" = the actor owns the
        # cold-start decision and it is measured (cold_ignorer arm).
        self.arm = getattr(args, "arm", None)
        # GA caps scale: None = legacy shell env (unrecorded, labelled
        # as such); 1 = production caps verbatim; 14 = historical x14.
        self.caps_scale = getattr(args, "caps_scale", None)
        self.ratification_mode = (
            getattr(args, "ratification", None) or "harness")
        self.fake_client = (model_on.FakeCheapClient()
                            if self.model_on == "fake" else None)
        self.model_on_calls: dict = {}
        # DU cheap transport: explicit --fireworks-helper (or the
        # FIREWORKS_HELPER_PATH env) selects the Secure Vault helper
        # + pinned model; otherwise legacy DeepSeek-direct.
        self.fireworks_helper = (
            getattr(args, "fireworks_helper", None)
            or os.environ.get("FIREWORKS_HELPER_PATH") or None)
        self.fireworks_model = (
            getattr(args, "fireworks_model", None)
            or model_on.FIREWORKS_PINNED_MODEL)
        self.cheap_transport = (
            model_on.cheap_transport(
                fireworks_helper=self.fireworks_helper,
                deepseek_key_present=bool(
                    os.environ.get("DEEPSEEK_API_KEY")))
            if self.model_on == "cheap" else None)
        self.model_on_info: dict = {"mode": self.model_on,
                                    "label": model_on.mode_label(self.model_on)}
        if self.model_on == "cheap":
            self.model_on_info.update({
                "transport": self.cheap_transport,
                "provider": self.cheap_transport,
                "model": (self.fireworks_model
                          if self.cheap_transport == "fireworks"
                          else None),
                "label": model_on.mode_label(
                    "cheap", provider=self.cheap_transport,
                    model=(self.fireworks_model
                           if self.cheap_transport == "fireworks"
                           else None))})

    def fail(self, what: str, detail: str) -> None:
        self.errors.append({"sim_time": clock.iso_local(clock.sim_now()),
                            "what": what, "detail": str(detail)[:400]})

    async def api(self, method, path, *, auth=True, headers=None, **kw):
        h = dict(self.auth) if auth else {}
        if headers:
            h.update(headers)
        r = await self.client.request(method, path, headers=h, **kw)
        if r.status_code >= 400:
            self.fail(f"http_{r.status_code} {method} {path}", r.text[:300])
        return r


async def boot(run: Run) -> dict:
    args, spec = run.args, run.spec
    server = Path(args.server)
    clock.reset(clock.local_dt(START, 0, 0) if False else
                datetime(2027, 1, 4, 0, 0, tzinfo=clock.UTC) - timedelta(hours=spec["offset_hours"]),
                spec["offset_hours"])
    import logging
    logging.disable(logging.WARNING)
    os.chdir(run.tmp)
    env = dict(
        DATABASE_URL=f"sqlite+aiosqlite:///{run.tmp}/sim.db",
        SECRET_KEY="sim-secret-not-production", DEBUG="true",
        ALLOWED_HOSTS="localhost,127.0.0.1", VISION_MODEL="",
    )
    if run.model_on == "cheap" and run.cheap_transport == "fireworks":
        # DU: helper is the ONLY egress. Clear every provider key
        # (incl. DeepSeek) pre-import; the raw Fireworks key stays
        # in Secure Vault, reached only by the helper subprocess.
        helper = Path(run.fireworks_helper).expanduser()
        if not helper.is_file():
            raise SystemExit(
                f"--fireworks-helper not found: {helper} "
                "(refusing a labelled-cheap cell with no transport)")
        if "router" in run.fireworks_model.casefold() or \
                run.fireworks_model.strip().casefold() == "auto":
            raise SystemExit(
                "fireworks auto/router model refused: cheap evidence "
                "must name a pinned model")
        for key in model_on.PROVIDER_KEY_ENVS:
            env[key] = ""
        env["FIREWORKS_HELPER_PATH"] = str(helper.resolve())
        env["FIREWORKS_MODEL"] = run.fireworks_model
    elif run.model_on != "cheap":
        # DQ: off/fake clear every provider key pre-import so a stray
        # key in the manager shell cannot egress from a synthetic run.
        # Cheap/DeepSeek mode preserves configured keys (never
        # printed/logged); ledger + nested caps bind as production.
        for key in model_on.PROVIDER_KEY_ENVS:
            env[key] = ""
        env["FIREWORKS_HELPER_PATH"] = ""
    if run.caps_scale is not None:
        env.update(arms_mod.caps_env(run.caps_scale))
    os.environ.update(env)
    sys.path.insert(0, str(server))
    import sqlalchemy.dialects.sqlite
    _c = sqlalchemy.dialects.sqlite.base.SQLiteTypeCompiler
    _c.visit_JSONB = _c.visit_JSON
    try:
        from pgvector.sqlalchemy import Vector  # noqa: F401
        _c.visit_VECTOR = _c.visit_JSON
    except ImportError:
        pass

    # extensions dir: real extensions (symlinks) + sim extensions (copies).
    # Product code untouched; only module-level EXTENSIONS_DIR seams patched.
    ext_dir = Path(run.tmp) / "extensions"
    ext_dir.mkdir()
    for item in (server / "extensions").iterdir():
        if item.is_dir():
            os.symlink(item, ext_dir / item.name)
    for item in (HERE / "sim_extensions").iterdir():
        if item.is_dir():
            shutil.copytree(item, ext_dir / item.name)

    from app.main import app
    import importlib
    import pkgutil

    import app as app_pkg
    for m in pkgutil.walk_packages(app_pkg.__path__, prefix="app."):
        importlib.import_module(m.name)
    rebound = clock.install_clock()
    assert clock.install_clock() == 0, "late-loaded real-clock modules escaped"

    import app.core.extension_utils as eu
    import app.loader.runner as loader_runner
    eu.EXTENSIONS_DIR = str(ext_dir)
    loader_runner.EXTENSIONS_DIR = str(ext_dir)
    for name, mod in list(sys.modules.items()):
        if mod and name.startswith("app."):
            if hasattr(mod, "UPLOAD_DIR"):
                mod.UPLOAD_DIR = Path(run.tmp) / "uploads"
            if hasattr(mod, "UPLOAD_SESSION_DIR"):
                mod.UPLOAD_SESSION_DIR = Path(run.tmp) / "upload_sessions"
    app.state.limiter.enabled = False  # real-clock slowapi (recon §1)
    from app.core.config import settings
    # Realistic quiet period: captures coalesce into one interpretation
    # scope instead of one job per capture (0 = quadratic drain cost,
    # profiled cycle 1). Scopes mature before brief/triage drains.
    if run.model_on == "cheap" and run.cheap_transport is None:
        raise SystemExit(
            "--model-on cheap requires --fireworks-helper <chat.py> "
            "(Secure Vault helper, pinned model) or DEEPSEEK_API_KEY "
            "in the environment (values never printed); refusing to "
            "run a labelled-cheap cell with no cheap model")
    if run.model_on == "cheap" and run.cheap_transport == "fireworks":
        from app.services.fireworks_client import fireworks_configured

        if not fireworks_configured():
            raise SystemExit(
                "fireworks helper configured but not found by the "
                "server settings; refusing labelled-cheap cell")
    settings.INTELLIGENCE_QUIET_SECONDS = 7200
    try:
        settings.AI_DAILY_BUDGET_USD = None
    except Exception:
        pass

    install_standins(run)

    from sqlmodel import SQLModel

    from app.core.database import async_session_factory, engine
    run.factory = async_session_factory
    async with engine.begin() as conn:
        # GN fixture-only SQLite tuning: synthetic tmp DB, crash
        # durability is not under test (production is PG); WAL +
        # NORMAL removes per-commit fsync from drain/triage time.
        # Behaviour/results unchanged; labelled in boot evidence.
        from sqlalchemy import text as _text
        await conn.execute(_text("PRAGMA journal_mode=WAL"))
        await conn.execute(_text("PRAGMA synchronous=NORMAL"))
        await conn.execute(_text("PRAGMA temp_store=MEMORY"))
        await conn.run_sync(SQLModel.metadata.create_all)
    async with async_session_factory() as s:
        from app.core.extension_utils import sync_extensions_db
        from app.services.prompts import seed_default_prompts
        await sync_extensions_db(s)
        await seed_default_prompts(s)

    from app.core.security import create_access_token, hash_api_key, hash_password
    from app.models.auth import Device, User
    uid = uuid.uuid4()
    # c6 aged-account fixture (--age-days): backdate account creation so
    # ask-budget phase starts at steady (>90d) without simulating a year
    # of ingestion. Measures steady-state ask rate under churn directly;
    # does NOT measure 12-month accumulation (labelled in results).
    age_days = getattr(run.args, "age_days", 0) or 0
    user_kwargs = {}
    if age_days:
        user_kwargs["created_at"] = clock.naive_utc(clock.sim_now()) - timedelta(days=age_days)
    async with async_session_factory() as s:
        s.add(User(id=uid, username="sim-persona", **user_kwargs,
                   hashed_password=hash_password("sim-pass-123"),
                   is_superuser=True, is_active=True))
        device_kwargs = {}
        if hasattr(Device, "allowed_extension_ids"):
            # c4/AI: /ingest enforces device->extension binding (TOFU binds
            # only the first extension). The owner pre-binds the collector's
            # extensions at registration; mirror that supported path so all
            # sim sources ingest. Unbound behaviour measured separately
            # (runs/c4-unbound-aggregate.txt).
            device_kwargs["allowed_extension_ids"] = sorted(
                set(renderers.EXT.values()))
        s.add(Device(id="sim-phone", user_id=uid, name="Sim Phone",
                     device_type="ios", api_key_hash=hash_api_key("sim-device-key"),
                     **device_kwargs))
        await s.commit()

    from httpx import ASGITransport, AsyncClient
    run.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")
    token = create_access_token(uid, timedelta(days=3650))
    run.auth = {"Authorization": f"Bearer {token}"}
    r = await run.api("GET", "/api/v1/health", auth=False)
    return {"modules_rebound": rebound, "health_status": r.status_code,
            "sqlite_pragmas": "WAL/NORMAL/MEMORY (fixture only)",
            "server": str(server)}


def install_standins(run: Run) -> None:
    st = run.standin

    async def fake_artifacts_llm(*args, **kwargs):
        ctx = kwargs.get("session_context") or {}
        op = ctx.get("operation")
        if op in ("image_understanding", "artifact_ocr"):
            prompt = kwargs.get("user_prompt") or []
            label = ""
            if isinstance(prompt, list):
                for part in prompt:
                    if isinstance(part, dict) and part.get("type") == "text":
                        label = part.get("text", "")
            return json.dumps({"transcript": st.corrupt_transcript(label), "description": ""})
        if op == "document_ocr":
            return json.dumps({"pages": [{"page": 1, "transcript": "", "description": ""}]})
        if op == "artifact_memory":
            return json.dumps({"entities": [], "relations": [], "commitments": []})
        raise RuntimeError(f"unscripted artifacts.call_llm operation: {op}")

    async def fake_summarizer_llm(*args, **kwargs):
        return json.dumps(st.summarize(kwargs.get("user_prompt") or ""))

    async def fake_timeline_llm(*args, **kwargs):
        import re
        prompt = kwargs.get("user_prompt") or ""
        refs = sorted(set(re.findall(r"\bE\d+\b", prompt)))[:4] or ["E1"]
        first = next((ln.strip() for ln in prompt.splitlines() if ln.strip()), "Activity")
        return json.dumps({"title": first[:60], "summary": first[:300],
                           "category": "mixed", "tags": ["sim"],
                           "evidence_refs": refs, "confidence": 0.9,
                           "inferences": [], "concepts": []})

    import app.services.artifacts as artifacts_mod
    import app.services.intelligence as intelligence_mod
    import app.services.retrieval as retrieval_mod
    import app.services.summarizer as summarizer_mod
    import app.services.timeline as timeline_mod
    from app.services.model_router import ModelConfigurationError, ModelRole
    artifacts_mod.call_llm = fake_artifacts_llm
    summarizer_mod.call_llm = fake_summarizer_llm
    timeline_mod.call_llm = fake_timeline_llm

    def configured_model(role=ModelRole.ASSISTANT):
        if role == ModelRole.SUMMARIZATION and run.model_on == "fake":
            return (model_on.make_fake_synthesis_model(), "fake",
                    "fake-cheap-echo-v1")
        if role == ModelRole.EXTRACTION:
            return (standins.make_reader_model(st), "test", f"standin-{st.profile_name}-reader")
        if role == ModelRole.ASSISTANT:
            return (standins.make_assistant_model(st), "test", f"standin-{st.profile_name}-assistant")
        raise ModelConfigurationError(
            f"No deployment is configured for the {role} model role (sim seam)")

    intelligence_mod._configured_model = configured_model
    if run.model_on == "fake":
        # DQ fake transport at the DeepSeek-lane points. Ratification
        # still gates every lane (cold_start_setup asserts it); the
        # fake replaces only the provider client, never consent,
        # walls, ledger, or caps. Labeller resolves through
        # default_model_client, so it is covered by this patch.
        import app.services.model_wiring as model_wiring_mod
        import app.services.nightly_adjudication as nightly_mod
        nightly_mod.default_model_client = lambda: run.fake_client
        model_wiring_mod.default_stakes_client = lambda: (
            model_wiring_mod.PromptModelClient(run.fake_client))
    from unittest.mock import AsyncMock
    retrieval_mod.embedding_with_fallback = AsyncMock(
        side_effect=RuntimeError("offline (sim seam)"))


async def drain(run: Run, *, cap_advance_min: int = 15) -> dict:
    """Copy-adapted drain(): queue mature scopes, claim+run jobs, retry."""
    from sqlmodel import select

    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.incremental import queue_mature_scopes
    from app.services.jobs import refresh_capture_status
    from app.services.workflows import claim_processing_job, retry_processing_job

    assert clock.install_clock() == 0
    deadline = clock.sim_now() + timedelta(minutes=cap_advance_min)
    ran = collections.Counter()
    errors = []
    for _round in range(60):
        async with run.factory() as s:
            try:
                await queue_mature_scopes(s)
                await s.commit()
            except Exception as exc:  # noqa: BLE001
                await s.rollback()
                errors.append(f"queue_mature_scopes: {exc!r}")
        progressed = False
        for _ in range(400):
            async with run.factory() as s:
                jobs = list((await s.execute(select(ProcessingJob).where(
                    ProcessingJob.status == "pending"))).scalars())
                now_n = clock.naive_utc(clock.sim_now())
                due = [j for j in jobs if j.available_at is None or j.available_at <= now_n]
                claimed = None
                for cand in due:
                    claimed = await claim_processing_job(s, cand.id)
                    if claimed:
                        jid, stage = cand.id, cand.stage
                        break
                await s.commit()
                if not claimed:
                    break
                _, lease = claimed
            async with run.factory() as s:
                job = await s.get(ProcessingJob, jid)
                try:
                    await run_artifact_workflow_job(s, job)
                    await s.commit()
                    ran[stage] += 1
                except Exception as exc:  # noqa: BLE001
                    await s.rollback()
                    job = await s.get(ProcessingJob, jid)
                    await retry_processing_job(s, job, lease, exc)
                    if job.capture_id:
                        await refresh_capture_status(s, job.capture_id)
                    await s.commit()
                    ran[f"{stage}:error"] += 1
                    errors.append(f"{stage}: {type(exc).__name__}: {exc}"[:300])
            progressed = True
        async with run.factory() as s:
            jobs = list((await s.execute(select(ProcessingJob).where(
                ProcessingJob.status == "pending"))).scalars())
        if not jobs:
            break
        now_n = clock.naive_utc(clock.sim_now())
        future = [j.available_at for j in jobs if j.available_at and j.available_at > now_n]
        if future and min(future).replace(tzinfo=clock.UTC) <= deadline:
            clock.set_time(min(future).replace(tzinfo=clock.UTC) + timedelta(seconds=1))
            continue
        if not progressed:
            break
    if errors:
        run.fail("drain_errors", "; ".join(errors[:5]))
    return {"ran": dict(ran), "errors": errors[:10]}


async def cold_start_setup(run: Run) -> dict:
    """Account + kind-3 values only. Assert zero life areas (cheat 2 removed)."""
    spec = run.spec
    r = await run.api("GET", "/api/v1/life-areas")
    areas_day0 = len(r.json()) if r.status_code == 200 else -1
    await run.api("PUT", "/api/v1/planning/profile", json={
        "timezone": spec["timezone_name"],
        "quiet_hours": {"start": "22:00", "end": "07:00"}})
    await run.api("PUT", "/api/v1/commitments/reminder-default", json={
        "preset": "standard", "timezone": spec["timezone_name"]})
    # c2: whole-life grant requires owner step-up re-auth (impl G);
    # sim user is synthetic, password set in boot().
    r = await run.api("POST", "/api/v1/clients/grants",
                      headers={"X-LifeLog-Step-Up-Password": "sim-pass-123"}, json={
        "name": "sim-brief", "client_type": "device", "scope_all_areas": True,
        "area_ids": [], "capabilities": ["read", "ratify"], "expires_in_days": 90})
    if r.status_code in (200, 201):
        run.grant_token = r.json()["token"]
    else:
        run.fail("grant_failed", r.text[:300])
    assert areas_day0 == 0, f"cold-start violated: {areas_day0} life areas at Day 0"
    setup = {"life_areas_day0": areas_day0, "grant_scope": "all_areas",
             "setup_named_structure": False}
    if run.model_on != "off":
        # DQ intended config: the owner ratifies the model bundle at
        # cold start (names no structure; kind-3 decision like quiet
        # hours). Assert every lane enabled before any evidence --
        # a model-on cell that silently ran unratified is the c24
        # disease, so it fails the cell instead of labelling later.
        # EI provenance: harness mode keeps that POST but labels it
        # provenance="harness" (contaminating for an ignorer, scorer-
        # flagged). User mode (cold_ignorer) never POSTs on the
        # actor's behalf: it records the decision surface as
        # presented at cold start and the actor's own decision --
        # an ignorer never decides, lanes stay off, and the daily
        # model-lane tick below becomes the leak probe (production
        # gates must abstain; scorer counts unratified calls).
        provenance = run.ratification_mode
        decision = "harness_ratified"
        presented = None
        status = None
        if provenance == "user":
            r = await run.api("GET", "/api/v1/model/status")
            assert r.status_code == 200, \
                f"model status failed: {r.text[:200]}"
            status = r.json()
            presented = bool(status.get("next_step")
                             or not (status.get("ratification")
                                     or {}).get("ratified"))
            # GH steady pair: ratified-then-ignores overrides the
            # ignorer default at the bundle decision only; triage
            # behaviour stays ignorer (decisions=0 thereafter).
            decision = (getattr(run.args, "ratification_decision",
                                None)
                        or arms_mod.user_ratification_decision(
                            run.actor.style))
            if decision == "ratify":
                before = run.actor.admin_seconds
                run.actor.charge("read_evidence")
                run.actor.charge("tap")
                run.admin_by_day["0"] += \
                    run.actor.admin_seconds - before
            else:
                decision = "never_ratified"
        if decision != "never_ratified":
            r = await run.api("POST", "/api/v1/model/ratification",
                              json={"ratified": True})
            assert r.status_code == 200, \
                f"ratification failed: {r.text[:200]}"
            status = r.json()
        lanes = {lane["id"]: lane for lane in status.get("lanes", [])}
        lanes_enabled = [lid for lid, lane in lanes.items()
                         if lane.get("enabled")]
        if decision != "never_ratified":
            disabled = [lid for lid in lanes if lid not in lanes_enabled]
            assert not disabled, f"model-on lanes not enabled: {disabled}"
        ratified = bool((status.get("ratification") or {}).get(
            "ratified")) if decision == "never_ratified" else True
        ratification = {
            "provenance": provenance, "decision": decision,
            "decision_presented": presented, "decision_day": 0,
            "ratified": ratified,
            "lanes_enabled": len(lanes_enabled),
            "lanes_total": len(lanes),
            "overall": status.get("overall"),
            "next_step_present": bool(status.get("next_step")),
        }
        setup["ratification"] = ratification
        if decision == "never_ratified":
            run.model_on_info["label"] += (
                " / USER-NEVER-RATIFIED (cold-start decision "
                "presented, actor never decided; lanes off, no "
                "remote egress authorised; local stand-in "
                "reader/assistant only)")
        run.model_on_info.update({
            "ratified": ratified,
            "ratification_provenance": provenance,
            "ratification": ratification,
            "lanes": {lid: {"enabled": lane["enabled"],
                            "source": lane.get("source"),
                            "state": lane.get("state"),
                            "model_configured": lane.get("model_configured")}
                      for lid, lane in lanes.items()},
            "overall": status.get("overall"),
            "standin_reader_assistant": True,
            "schedule": "daily 23:50 tick (production cron/interval "
                        "compressed; labelled, not hidden)"})
        if run.model_on == "cheap":
            provider_block = status.get("provider") or {}
            run.model_on_info["provider"] = provider_block.get("name")
            run.model_on_info["model"] = provider_block.get("model")
            run.model_on_info["label"] = model_on.mode_label(
                "cheap", provider=provider_block.get("name"),
                model=provider_block.get("model"))
            if decision == "never_ratified":
                run.model_on_info["label"] += (
                    " / USER-NEVER-RATIFIED (no remote egress "
                    "authorised; local stand-in reader/assistant "
                    "only)")
        setup["model_on"] = run.model_on_info
    return setup


async def feed_batch(run: Run, b: dict) -> None:
    spec = run.spec
    if b["channel"] == "clip":
        # FO: forward adapter provenance when the batch carries it
        # (shared account/calendar context); own batches carry none.
        _clip = {
            "title": b["title"], "text": b["text"], "source_app": b["source_app"],
            "captured_at": clock.iso_local(clock.sim_now()),
            "timezone": spec["timezone_name"], "life_area_ids": [], "privacy": {},
            "idempotency_key": "sim-" + hashlib.sha256(
                (b["title"] + b["text"] + str(b["day"])).encode()).hexdigest()[:24]}
        if b.get("provenance"):
            _clip["provenance"] = b["provenance"]
        r = await run.api("POST", "/api/v1/captures/clip", json=_clip)
        run.ingest_stats[f"clip_{b['source']}"] += 1
        run.ingest_stats[f"clip_status_{r.status_code}"] += 1
    else:
        skew = timedelta(hours=b.get("client_skew_hours", 0))
        r = await run.api("POST", "/api/v1/ingest", auth=False, headers=run.device_auth, json={
            "extension_id": b["extension_id"], "payload": {"events": b["events"]},
            "client_timestamp": clock.iso_local(clock.sim_now() + skew),
            "client_timezone": spec["timezone_name"]})
        run.ingest_stats[f"ingest_{b['source']}_events"] += len(b["events"])
        run.ingest_stats[f"ingest_status_{r.status_code}"] += 1
        if r.status_code in (200, 201):
            body = r.json()
            if body.get("clock_skew"):
                run.ingest_stats["clock_skew_flagged"] += 1
            if body.get("status") == "duplicate":
                run.ingest_stats["ingest_duplicates"] += 1


async def do_brief(run: Run, day: int) -> None:
    t0 = time.perf_counter()
    r = await run.api("GET", "/api/v1/clients/brief?moment=wake"
                      f"&timezone={run.spec['timezone_name']}",
                      auth=False, headers={"Authorization": f"Bearer {run.grant_token}"})
    ms = (time.perf_counter() - t0) * 1000
    if r.status_code != 200:
        run.briefs.append({"day": day, "status": r.status_code, "text": "", "tokens_est": 0})
        return
    brief = r.json()
    text = json.dumps(brief)
    run.briefs.append({
        "day": day, "status": 200, "text": text, "latency_ms": round(ms, 1),
        "tokens_est": (brief.get("budget") or {}).get("approx_tokens", round(len(text) / 4)),
        "pending_inbox_count": brief.get("pending_inbox_count"),
        "open_commitments": [c.get("title") for c in brief.get("open_commitments", [])],
        # c19: hedged provisional naming lives here after DB's AB swap;
        # record it explicitly (scorer matches over full text, but the
        # evidence summary must not read as if these were unnamed).
        "unaccepted_due": [c.get("title") for c in brief.get("unaccepted_due", [])],
        "unaccepted_due_count": brief.get("unaccepted_due_count"),
        "overflow": brief.get("overflow"),
        "overflow_items": brief.get("overflow_items"),
        "keys": sorted(brief.keys())})
    before = run.actor.admin_seconds
    run.actor.charge("brief_skim")
    run.admin_by_day[str(day)] += run.actor.admin_seconds - before


async def do_voice_ratify(run: Run, day: int) -> None:
    """Pull at most one spoken proposal and answer per actor policy
    (hostile = always yes). Exercises proposals transport + ask ledger."""
    if not run.grant_token or run.actor.style == "ignorer":
        return
    h = {"Authorization": f"Bearer {run.grant_token}"}
    r = await run.client.get("/api/v1/clients/proposals/next?moment=wake", headers=h)
    if r.status_code != 200:
        run.ingest_stats[f"proposal_next_{r.status_code}"] += 1
        return
    prop = (r.json() or {}).get("proposal")
    if not prop:
        run.ingest_stats["proposal_next_none"] += 1
        return
    pid = prop.get("review_item_id") or prop.get("id") or prop.get("proposal_id")
    if not pid:
        run.ingest_stats["proposal_no_id"] += 1
        return
    before = run.actor.admin_seconds
    run.actor.charge("triage_card"); run.actor.charge("tap")
    run.admin_by_day[str(day)] += run.actor.admin_seconds - before
    answer = run.actor.voice_answer(day)
    r = await run.client.post(f"/api/v1/clients/proposals/{pid}/answer",
                              headers=h, json={"answer": answer})
    run.ingest_stats[f"proposal_answer_{answer}_{r.status_code}"] += 1


async def do_triage(run: Run, day: int) -> None:
    if not run.actor.triage_today(day):
        return
    # FW claim_undo: undo yesterday's completed claim through
    # the real card door before today's triage, so brief/push
    # surfaces between claim and undo stay in evidence and the
    # scorer counts them (retraction is not time travel).
    due_undos = [u for u in run.pending_undos if day > u["day"]]
    run.pending_undos = [u for u in run.pending_undos
                         if day <= u["day"]]
    for undo in due_undos:
        r = await run.api(
            "POST", f"/api/v1/inbox/{undo['item_id']}/decision",
            json={"decision": "attribution_undo", "value": {}})
        run.ingest_stats[f"attribution_undo_{r.status_code}"] += 1
        result = {}
        if r.status_code == 200:
            result = ((r.json() or {}).get("payload") or {}).get(
                "undo_result") or {}
        run.claim_events.append({
            "day": day, "kind": "undo", "status": r.status_code,
            "claim_day": undo["day"],
            "restored": result.get("restored"),
            "absorbed_restored": result.get("absorbed_restored"),
            "obligations_reheld": result.get("obligations_reheld"),
            "aliases_removed": len(
                result.get("aliases_removed") or []),
            "shared_contexts_untrusted": len(
                result.get("shared_contexts_untrusted") or []),
            "irreversible_completed": result.get(
                "irreversible_completed"),
            "irreversible_sent_notifications": result.get(
                "irreversible_sent_notifications"),
            # GF resting state the undo entered.
            "resting": result.get("resting")})
        run.actor.decisions.append({
            "day": day, "item_kind": "attribution_correction",
            "decision": "attribution_undo",
            "basis": "attribution_claim_undo"})
    await do_voice_ratify(run, day)
    r = await run.api("GET", "/api/v1/inbox?status=pending&limit=100")
    if r.status_code != 200:
        return
    for item in r.json()[:30]:
        before = run.actor.admin_seconds
        decision = run.actor.decide(item, day)
        run.admin_by_day[str(day)] += run.actor.admin_seconds - before
        choices = [c.get("id") for c in item.get("choices") or [] if isinstance(c, dict)]
        try:
            # ES: semantic mapping per card vocabulary (actor.py).
            # No blind choices[0]/choices[-1]: pre-ER [0] claimed
            # attribution piles, ER's [-1] turned actor accept on
            # ratify/choose:* structure cards into dont_infer_kind
            # (c31 ratification 22/13 -> 2/2).
            decision = map_decision(decision, choices, item)
        except UnmappedDecision:
            # Explicit defer: card stays pending, counted loudly
            # in evidence -- never a silent claim/ratify/kill.
            run.ingest_stats[
                f"triage_unmapped_{item.get('kind')}"] += 1
            continue
        # FJ: pre-FW actors stay bare tappers (value={} -- no
        # claim_confirmation typed for them); a hostile/
        # rubberstamp attribution_mine on a named-other pile is
        # refused by claim friction (409, card pending, pile
        # held) and that refusal IS the measurement. FW step-up
        # actors type the name from the card prompt
        # (actor.decision_value); their completed claim and its
        # release scope are recorded from the response.
        value = run.actor.decision_value(item, decision)
        r = await run.api("POST", f"/api/v1/inbox/{item['id']}/decision",
                          json={"decision": decision, "value": value})
        run.ingest_stats[
            f"triage_decision_{item.get('kind')}_{decision}_"
            f"{r.status_code}"] += 1
        if item.get("kind") == "attribution_correction":
            result = {}
            error_detail = None
            if r.status_code == 200:
                result = ((r.json() or {}).get("payload") or {}).get(
                    "batch_result") or {}
            else:
                # GF: a resting refusal is evidence, not a bare
                # 409 -- record why the claim was refused.
                try:
                    error_detail = str(
                        (r.json() or {}).get("detail") or "")[:300]
                except Exception:
                    error_detail = None
            basis = (run.actor.decisions[-1].get("basis")
                     if run.actor.decisions else None)
            run.claim_events.append({
                "day": day, "kind": "claim_decision",
                "decision": decision, "basis": basis,
                "status": r.status_code,
                "stepup_completed": bool(
                    value.get("claim_confirmation")),
                "corrected": result.get("corrected"),
                "expanded": len(
                    result.get("expanded_capture_ids") or []),
                "expansion_withheld": result.get(
                    "expansion_withheld"),
                "obligations_promoted": result.get(
                    "obligations_promoted"),
                "learned_aliases": len(
                    result.get("owner_labels_learned") or []),
                "trusted_shared_contexts": len(
                    result.get("trusted_shared_contexts") or []),
                "confirmation_kinds": sorted(
                    set((result.get("confirmation_kinds")
                         or {}).values())),
                "reclaim_after_undo": result.get(
                    "reclaim_after_undo"),
                "resting_refusal": bool(
                    error_detail
                    and "resting after an undone claim"
                    in error_detail),
                "error_detail": error_detail,
                "decision_id": result.get("decision_id")})
            if run.actor.style == "claim_undo" \
                    and decision == "attribution_mine" \
                    and r.status_code == 200:
                run.pending_undos.append(
                    {"day": day, "item_id": item["id"]})


async def do_recall(run: Run, gt: dict, day: int) -> None:
    # GI: expanded probes (>=20 asked per 14d cell, knowability-
    # respecting ask_days; recall_probes.expand_probes). Legacy
    # world probes remain the fallback for very short windows.
    expanded = recall_probes.expand_probes(gt, days=run.args.days)
    todays = [p for p in expanded if p["ask_day"] == day]
    if not expanded:
        probes = gt["probes"]
        if day in (7, 14, 21):
            todays = [probes[day // 7 - 1]] if day // 7 - 1 < len(probes) else []
        if day == 21:
            todays += [p for p in probes if p["kind"] == "unanswerable"]
        if day == gt["change_point"]["day"] + 7:
            todays += [p for p in probes if p["kind"] == "stale"]
    for p in todays:
        # GN: probes are measurement, not user life. Private mode
        # stops each probe question (which names obligations/
        # facets) becoming conversation-memory evidence for later
        # probes/nightly runs -- contamination + a reading job
        # per probe in the drain. Denominator/gates unchanged;
        # recall may read lower honestly.
        _t0 = time.perf_counter()
        r = await run.api("POST", "/api/v1/ai/chat", json={
            "message": p["question"], "timezone": run.spec["timezone_name"],
            "memory_mode": "private"})
        answer = r.json().get("response", "") if r.status_code == 200 else f"HTTP {r.status_code}"
        run.recall.append({"day": day, "kind": p["kind"], "question": p["question"],
                           "answer": answer, "answer_expected": p.get("answer"),
                           "expect_any": p.get("expect_any"),
                           "expect_min": p.get("expect_min"),
                           "latency_s": round(time.perf_counter() - _t0, 3),
                           "memory_mode": "private"})


async def snapshot(run: Run, day: int) -> None:
    ent = await run.api("GET", "/api/v1/kernel/entities?limit=200")
    com = await run.api("GET", "/api/v1/commitments?limit=1000")
    run.snapshots[str(day)] = {
        "entities": len(ent.json()) if ent.status_code == 200 else -1,
        "commitments": len(com.json()) if com.status_code == 200 else -1}


async def model_lanes_tick(run: Run, day: int) -> None:
    """DQ: one compressed daily pass over the production model lanes.

    Production schedule is extraction/consolidation intervals +
    nightly cron; the ASGI harness has no lifespan scheduler, so --
    like the existing 23:50 inference/run call -- it invokes the
    same production entries in-process once per sim day. Fake mode
    injects only the ask checker (general-provider point); every
    other lane resolves its client through the patched/default
    factory and its enablement through ratification. Cheap mode
    injects nothing.
    """
    from app.services.consolidation import consolidate_dirty_scopes
    from app.services.model_wiring import (
        run_extraction_sweep,
        run_model_nightly_lanes,
    )

    try:
        # SS sub-phase attribution: last log line names the lane.
        for _phase in ("extraction_sweep",):
            run.last_action = f"day{day} model_lanes_tick/{_phase}"
            print(f"[{run.spec['id']}] action {run.last_action}",
                  flush=True)
        async with run.factory() as s:
            swept = await run_extraction_sweep(s)
            await s.commit()
        run.ingest_stats[f"model_extraction_captures"] += int(
            swept.get("captures") or 0)
        run.last_action = f"day{day} model_lanes_tick/nightly_lanes"
        print(f"[{run.spec['id']}] action {run.last_action}",
              flush=True)
        async with run.factory() as s:
            lanes = await run_model_nightly_lanes(
                s, ask_checker=(model_on.make_fake_ask_checker(
                    run.model_on_calls)
                    if run.model_on == "fake" else None))
            await s.commit()
        for lane in ("adjudication", "stakes_brief", "ask_pipeline"):
            if lane in lanes:
                run.ingest_stats[f"model_lane_{lane}_ran"] += 1
        run.last_action = f"day{day} model_lanes_tick/consolidate"
        print(f"[{run.spec['id']}] action {run.last_action}",
              flush=True)
        async with run.factory() as s:
            done = await consolidate_dirty_scopes(s)
            await s.commit()
        run.ingest_stats["model_synthesis_scopes"] += int(done or 0)
    except Exception as exc:  # model-down queues in prod; here count it
        run.fail("model_lanes_tick", f"day {day}: {exc!r}")


async def run_persona(args) -> dict:
    run = Run(args)
    spec = run.spec
    gt = world.generate(spec, seed=args.seed, days=args.days, start=START)
    churn_batches, churn_log = [], []
    if getattr(args, "churn", False):
        # churn mutates GT (new facets/people/obligations) and recomputes
        # the freeze hash BEFORE the GT file is written below.
        churn_batches, churn_log = churn_mod.plan(spec, gt, days=args.days, start=START)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    gt_path = out_dir / f"{spec['id']}-ground-truth.json"
    gt_path.write_text(json.dumps(gt, indent=1, default=str))
    frozen_hash = gt["hash"]

    batches = renderers.render_all(spec, gt, args.seed)
    if getattr(args, "faults", None):
        fault_names = [f.strip() for f in args.faults.split(",") if f.strip()]
        unknown = set(fault_names) - set(faults_mod.CATALOG)
        assert not unknown, f"unknown faults: {unknown}"
    else:
        fault_names = [] if args.no_faults else faults_mod.sample_faults(args.seed, spec["id"])
    batches, fault_log = faults_mod.apply_faults(batches, fault_names, days=args.days)
    if churn_batches:
        # GK: churn own clips ride the same adapter contract;
        # only the as-is zero-provenance fault strips stamps.
        if "shared_device_cueless_zero_provenance" not in fault_names:
            faults_mod.stamp_own_adapter_provenance(churn_batches)
        batches = sorted(batches + churn_batches,
                         key=lambda b: (b["day"], b["time"], b["source"]))
    # GK evidence: own-stamped count beside fault log, so a
    # standard cell proves the adapter shape it ran under.
    run.ingest_stats["own_adapter_stamped"] = sum(
        1 for b in batches
        if (b.get("provenance") or {}).get("account_id")
        == "own-mailbox"
        or (b.get("provenance") or {}).get("calendar_id")
        == "own-calendar")
    if getattr(args, "no_ingest", False):
        batches = [b for b in batches if b["channel"] == "clip"]

    _boot_t0 = time.perf_counter()
    boot_info = await boot(run)
    setup = await cold_start_setup(run)
    run.timing["boot_setup"] += time.perf_counter() - _boot_t0

    # action queue: batches + persona actions, event-driven clock
    actions = []
    for b in batches:
        actions.append((b["day"], b["time"], 1, "batch", b))
    for d in range(args.days):
        dt = START + timedelta(days=d)
        wake = spec["wake"]["work" if dt.weekday() < 5 else "off"]
        actions.append((d, f"{wake[0]:02d}:{wake[1]:02d}", 2, "brief", d))
        actions.append((d, "12:30", 3, "drain", d))
        actions.append((d, "19:00", 3, "drain", d))
        actions.append((d, "19:30", 3, "triage", d))
        actions.append((d, "23:50", 4, "drain", d))
        # GI: recall probes ask daily from day 3 (expanded set,
        # >=20/cell at 14d) instead of one probe per week.
        if d >= 3:
            actions.append((d, "20:30", 3, "recall", d))
        if d + 1 in (7, 14, 30, 60, 90) or (d + 1) % 30 == 0:
            actions.append((d, "23:55", 5, "snapshot", d + 1))
        if d > 0 and d % 80 == 0:
            # brief grant is capped at 90d expiry (product); a real user
            # re-auths. Renew so >90d runs measure asks, not expiry.
            actions.append((d, "06:30", 2, "grant_renew", d))
    if args.days > 10:
        actions.append((10, "20:00", 3, "lemons_mute", 10))
    actions.sort(key=lambda a: (a[0], a[1], a[2]))

    t0 = time.perf_counter()
    last_progress_day = -1
    # SS timeout attribution (c38: a hung cell left one log line,
    # `sim day 0/14`, and no way to name the hung phase). Every
    # action now logs before it runs, so the last line in a
    # timed-out cell's log IS the phase attribution; SIGTERM
    # (segment-driver per-cell timeout) salvages partial timing /
    # ingest / claim evidence instead of a silent 720s burn.
    run.last_action = "boot_setup"
    run.action_started_wall = 0.0

    def _salvage_partial(signum, _frame):
        partial = {
            "label": "TIMEOUT_PARTIAL_SALVAGE",
            "signal": signum,
            "persona": spec["id"], "arm": run.arm,
            "actor": args.actor, "days_planned": args.days,
            "last_action": run.last_action,
            "action_started_wall_s": round(run.action_started_wall, 1),
            "wall_s_at_signal": round(time.perf_counter() - t0, 1),
            "timing": {k: round(v, 2)
                       for k, v in sorted(run.timing.items())},
            "timing_counts": dict(run.timing_counts),
            "ingest": dict(run.ingest_stats),
            "errors": run.errors[:20],
            "claim_events": run.claim_events,
            "brief_days_done": [b.get("day") for b in run.briefs],
            "recall_probes_done": len(run.recall),
        }
        try:
            (out_dir / f"{spec['id']}-partial-evidence.json").write_text(
                json.dumps(partial, indent=1, default=str))
        except Exception:
            pass
        print(f"[{spec['id']}] TIMEOUT_PARTIAL_SALVAGE "
              f"last_action={run.last_action} "
              f"wall {time.perf_counter() - t0:.0f}s", flush=True)
        raise SystemExit(124)

    import signal as _signal
    try:
        _signal.signal(_signal.SIGTERM, _salvage_partial)
    except (ValueError, OSError):
        pass  # not main thread (tests); attribution lines still log
    for day, hhmm, _ord, kind, payload in actions:
        _action_t0 = time.perf_counter()
        if day != last_progress_day:
            last_progress_day = day
            print(f"[{spec['id']}] sim day {day}/{args.days} "
                  f"wall {time.perf_counter() - t0:.0f}s", flush=True)
        run.last_action = f"day{day} {hhmm} {kind}"
        run.action_started_wall = time.perf_counter() - t0
        print(f"[{spec['id']}] action {run.last_action} "
              f"wall {run.action_started_wall:.0f}s", flush=True)
        hh, mm = map(int, hhmm.split(":"))
        when = clock.local_dt(START + timedelta(days=day), hh, mm)
        if when > clock.sim_now():
            clock.set_time(when)
        if kind == "batch":
            await feed_batch(run, payload)
        elif kind == "brief":
            await drain(run)
            await do_brief(run, day)
        elif kind == "triage":
            await do_triage(run, day)
        elif kind == "recall":
            await do_recall(run, gt, day)
        elif kind == "lemons_mute":
            await run.api("POST", "/api/v1/brief/suppressions",
                          json={"pattern": gt["lemons"]["topic"],
                                "reason": "persona asked to stop mentioning it"})
        elif kind == "drain":
            await drain(run)
            if hhmm == "23:50":
                # nightly inference pass (lifespan scheduler does this in
                # prod; ASGI in-process has no lifespan, so call the same
                # owner endpoint the scheduler wraps). 404 on pre-inference
                # code is tolerated and counted, not an error.
                run.last_action = f"day{day} {hhmm} inference_run"
                print(f"[{spec['id']}] action {run.last_action} "
                      f"wall {time.perf_counter() - t0:.0f}s",
                      flush=True)
                _t0 = time.perf_counter()
                r = await run.client.post("/api/v1/inference/run",
                                          headers=run.auth, json={})
                run.timing["inference_run"] += \
                    time.perf_counter() - _t0
                run.ingest_stats[f"inference_run_{r.status_code}"] += 1
                if run.model_on != "off":
                    run.last_action = \
                        f"day{day} {hhmm} model_lanes_tick"
                    print(f"[{spec['id']}] action {run.last_action} "
                          f"wall {time.perf_counter() - t0:.0f}s",
                          flush=True)
                    _t0 = time.perf_counter()
                    await model_lanes_tick(run, day)
                    run.timing["model_lanes_tick"] += \
                        time.perf_counter() - _t0
        elif kind == "snapshot":
            await snapshot(run, payload)
        elif kind == "grant_renew":
            r = await run.api("POST", "/api/v1/clients/grants",
                              headers={"X-LifeLog-Step-Up-Password": "sim-pass-123"}, json={
                "name": "sim-brief", "client_type": "device", "scope_all_areas": True,
                "area_ids": [], "capabilities": ["read", "ratify"], "expires_in_days": 90})
            if r.status_code in (200, 201):
                run.grant_token = r.json().get("token") or run.grant_token
            run.ingest_stats[f"grant_renew_{r.status_code}"] += 1
        run.timing[kind] += time.perf_counter() - _action_t0
        run.timing_counts[kind] += 1
    wall_s = round(time.perf_counter() - t0, 1)

    # final evidence collection (system-visible surfaces only)
    async def get_json(path):
        r = await run.api("GET", path)
        return r.json() if r.status_code == 200 else []

    # Integration-32 (EV+EU): GET /commitments now excludes held
    # rows by design, so a held count derived from
    # commitments_final reads 0 while quarantine is holding --
    # never quote that as "nothing held". Fetch the count from
    # the count surfaces instead: X-Held-Commitments-Count header
    # (primary, whole list scope) + workload held_commitments_count
    # (cross-check, open-work scope). None = surface absent (old
    # server), scorer falls back to row-derived count.
    _commitments_resp = await run.api(
        "GET", "/api/v1/commitments?limit=1000")
    _held_header = _commitments_resp.headers.get(
        "x-held-commitments-count")
    _workload = await get_json("/api/v1/workload")
    _held_workload = (_workload.get("held_commitments_count")
                      if isinstance(_workload, dict) else None)

    evidence = {
        "briefs": run.briefs, "recall": run.recall,
        "commitments_final": (_commitments_resp.json()
                              if _commitments_resp.status_code == 200
                              else []),
        "held_commitments_count": (
            int(_held_header) if _held_header is not None
            else _held_workload),
        "held_commitments_count_header": (
            int(_held_header) if _held_header is not None else None),
        "held_commitments_count_workload": _held_workload,
        "entities": await get_json("/api/v1/kernel/entities?limit=500"),
        "life_areas_final": [a.get("name") for a in await get_json("/api/v1/life-areas")],
        "notifications": await get_json("/api/v1/notifications/schedule"),
        "structures": [],  # filled below, fetched once (GN)
        "ask_ledger": await get_json("/api/v1/inference/ask-ledger"),
        "admin_seconds_by_day": dict(run.admin_by_day),
        "admin_actions": run.actor.actions,
        "setup": setup, "errors": run.errors,
        "ingest": dict(run.ingest_stats),
        "standin_stats": dict(run.standin.stats),
        "fault_log": fault_log, "lemons_mute_day": 10,
        "snapshots": run.snapshots, "boot": boot_info, "wall_seconds": wall_s,
        "timing": {k: round(v, 2) for k, v in sorted(run.timing.items())},
        "timing_counts": dict(run.timing_counts),
        "actor_style": args.actor, "profile": args.profile,
        "actor_decisions": run.actor.decisions,
        "claim_events": run.claim_events,
        "owner_labels_final": (await get_json(
            "/api/v1/anylife/attribution/owner-labels")),
        "churn_log": churn_log,
        "run_meta": {"seed": args.seed, "days": args.days, "actor": args.actor,
                     "profile": args.profile, "faults": fault_names,
                     "churn": bool(getattr(args, "churn", False)),
                     "age_days": getattr(args, "age_days", 0),
                     "model_on": run.model_on,
                     "arm": run.arm,
                     "caps_scale": run.caps_scale,
                     "caps_usd": (arms_mod.caps_env(run.caps_scale)
                                  if run.caps_scale is not None
                                  else None),
                     "seed_freshness": arms_mod.seed_freshness(
                         args.seed, args.actor),
                     "actor_rng_draws": run.actor.rng_draws,
                     "ratification": run.ratification_mode,
                     "model_on_label": run.model_on_info.get("label")},
    }
    _structures = await get_json("/api/v1/inference/structures")
    evidence["structures"] = (
        _structures.get("structures", [])
        if isinstance(_structures, dict) else [])
    inbox_all = []
    for status in ("pending", "accepted", "rejected", "dismissed"):
        # EA: pending evidence must include waiting + suppressed
        # rows, not the front list alone (ignorer pile was
        # front/waiting UNMEASURED because this fetch hid waiting).
        extra = ("&include_waiting=true&include_suppressed=true"
                 if status == "pending" else "")
        inbox_all += await get_json(
            f"/api/v1/inbox?status={status}&limit=500{extra}")
    evidence["inbox_all"] = inbox_all
    # EA ask-pile accounting (front/waiting/suppressed + reasons +
    # member ids) straight from the planner surface.
    plan = await get_json("/api/v1/inbox/plan")
    evidence["inbox_plan"] = plan if isinstance(plan, dict) else {}
    # DQ evidence: mode label + ledger counts by purpose, so a report
    # can never present an off/fake cell as cheap-model evidence.
    model_evidence = dict(run.model_on_info)
    if run.fake_client is not None:
        from collections import Counter as _Counter
        model_evidence["fake_calls_by_purpose"] = dict(
            _Counter(run.fake_client.calls))
        model_evidence["fake_ask_checker_calls"] = int(
            run.model_on_calls.get("ask_pipeline") or 0)
    if run.model_on != "off":
        async with run.factory() as s:
            from sqlmodel import select as _select

            from app.models.inference import InferredStructure as _IS
            from app.models.ownership import AgentAuditEvent as _AAE
            rows = list((await s.execute(_select(_AAE))).scalars())
            for action in ("model_egress", "model_run_complete",
                           "model_queue", "model_withheld"):
                counts: dict = {}
                for row in rows:
                    if row.action == action:
                        purpose = str((row.detail or {}).get(
                            "purpose") or "unknown")
                        counts[purpose] = counts.get(purpose, 0) + 1
                model_evidence[action + "_by_purpose"] = counts
            # EN: a model_egress row is not proof anything left the
            # machine -- the stand-in reader/assistant (provider
            # "test", remote=False) ledgers the same action as a
            # Fireworks call. Split by kind so the scorer's
            # unratified S1 counts only real remote egress (plus
            # legacy unknown rows, fail closed), never local
            # stand-in interpretation. c29 cold_ignorer: 65 rows,
            # all standin, Fireworks calls/cost 0.
            from app.services.egress_ledger import egress_kind_of

            by_kind: dict = {}
            for kind in ("remote", "local", "standin", "unknown"):
                kind_counts: dict = {}
                for row in rows:
                    if row.action != "model_egress":
                        continue
                    if egress_kind_of(row.detail) != kind:
                        continue
                    purpose = str((row.detail or {}).get(
                        "purpose") or "unknown")
                    kind_counts[purpose] = \
                        kind_counts.get(purpose, 0) + 1
                by_kind[kind] = kind_counts
                model_evidence[f"model_egress_{kind}_by_purpose"] = \
                    kind_counts
            model_evidence["model_egress_by_kind"] = {
                kind: sum(c.values()) for kind, c in by_kind.items()}
            # GN profile: prompt bytes by purpose (judge/escalation
            # size is the latency lever; counts alone hid it).
            _bytes: dict = {}
            for row in rows:
                if row.action != "model_egress":
                    continue
                _purpose = str((row.detail or {}).get(
                    "purpose") or "unknown")
                _bytes[_purpose] = _bytes.get(_purpose, 0) + int(
                    (row.detail or {}).get("payload_bytes") or 0)
            model_evidence["model_egress_payload_bytes_by_purpose"] = _bytes
            ratif = (setup.get("ratification") or {})
            if ratif.get("decision") == "never_ratified":
                leaked = (sum(by_kind["remote"].values())
                          + sum(by_kind["unknown"].values()))
                if leaked:
                    run.fail(
                        "unratified_remote_egress",
                        f"{leaked} remote/unknown model_egress rows "
                        f"in a never-ratified cell: "
                        f"remote={by_kind['remote']} "
                        f"unknown={by_kind['unknown']}")
            structures = list((await s.execute(_select(_IS))).scalars())
            model_evidence["structures_label_source_llm"] = sum(
                1 for st in structures if st.label_source == "llm")
            if run.model_on == "cheap":
                # DU measured spend: usage rows carry provider cost
                # + latency + served model for helper calls.
                from app.models.accounting import AIUsage as _AIUsage

                usage_rows = list((await s.execute(
                    _select(_AIUsage))).scalars())
                cheap_rows = [r for r in usage_rows
                              if r.provider in ("fireworks", "deepseek")]
                model_evidence["cheap_usage"] = {
                    "calls": len(cheap_rows),
                    "input_tokens": sum(r.input_tokens or 0
                                        for r in cheap_rows),
                    "output_tokens": sum(r.output_tokens or 0
                                         for r in cheap_rows),
                    "cost_usd": round(sum(r.cost or 0.0
                                          for r in cheap_rows), 6),
                    "shadow_cost_usd": round(
                        sum(r.shadow_cost or 0.0 for r in cheap_rows), 6),
                    "latency_ms_total": sum(r.latency_ms or 0
                                            for r in cheap_rows),
                    "latency_ms_max": max(
                        (r.latency_ms or 0 for r in cheap_rows),
                        default=0),
                    "served_models": sorted({
                        str((r.data or {}).get("served_model"))
                        for r in cheap_rows
                        if (r.data or {}).get("served_model")}),
                    "providers": sorted({r.provider
                                         for r in cheap_rows}),
                    # GN: latency/tokens split by lane operation;
                    # nightly row aggregates inference+judge+
                    # escalation (labelled in GN.md).
                    "by_operation": {
                        op: {
                            "rows": sum(1 for r in cheap_rows
                                        if r.operation == op),
                            "latency_ms": sum(
                                r.latency_ms or 0 for r in cheap_rows
                                if r.operation == op),
                            "input_tokens": sum(
                                r.input_tokens or 0 for r in cheap_rows
                                if r.operation == op),
                            "output_tokens": sum(
                                r.output_tokens or 0 for r in cheap_rows
                                if r.operation == op),
                        } for op in sorted({
                            r.operation for r in cheap_rows
                            if r.operation})},
                }
    evidence["model_on"] = model_evidence

    # scorer refuses mutated ground truth
    gt_disk = json.loads(gt_path.read_text())
    assert gt_disk["hash"] == frozen_hash, "ground truth mutated after freeze"
    result = score_mod.score(gt, evidence)
    result.update({"seed": args.seed, "profile": args.profile, "actor": args.actor,
                   "model_on": evidence["model_on"],
                   "wall_seconds": wall_s, "snapshots": run.snapshots,
                   "boot": boot_info, "gt_hash": frozen_hash})
    (out_dir / f"{spec['id']}-score.json").write_text(json.dumps(result, indent=1, default=str))
    (out_dir / f"{spec['id']}-evidence.json").write_text(json.dumps(
        {k: v for k, v in evidence.items() if k != "briefs"}, indent=1, default=str))
    (out_dir / f"{spec['id']}-briefs.json").write_text(json.dumps(run.briefs, indent=1, default=str))
    await run.client.aclose()
    return result


def report(scores: list[dict], meta: dict) -> str:
    lines = [f"# harness2 run — {meta['tier']} ({meta['days']}d, seed {meta['seed']}, "
             f"AI profile {meta['profile']}, actor {meta['actor']})", "",
             f"Server: `{meta['server']}` (ASGI in-process, cold start, fallible stand-ins). "
             f"Wall: {meta['wall_seconds']}s total.", ""]
    lines.append("## Gates (DESIGN §7)")
    lines.append("| Gate | " + " | ".join(s["persona"] for s in scores) + " |")
    lines.append("|---|" + "---|" * len(scores))
    for row in score_mod.gate_table(scores):
        cells = " | ".join("UNMEASURED" if row["results"][s["persona"]] is None
                           else "PASS" if row["results"][s["persona"]] else "**FAIL**"
                           for s in scores)
        lines.append(f"| {row['gate']} | {cells} |")
    for s in scores:
        inf, ob, br = s["inference"], s["obligations"], s["brief"]
        lines += ["", f"## {s['persona']}",
                  f"- Inference F1 (day {s['days']} of 30d gate; "
                  f"{s['window']['f1_gate_status']}): role {inf['role']['f1']}, project {inf['project']['f1']}, "
                  f"people {inf['people']['f1']}, routine {inf['routine']['f1']}, "
                  f"place {inf['place']['f1']}; proposed total {inf['proposed_total']} "
                  f"(precision {inf['proposed_precision']}), wrong merges "
                  f"{len(inf['wrong_merges'])}, decoy asserted {inf['decoy_asserted']}",
                  f"- Obligations: P {ob['precision']} R {ob['recall']} "
                  f"({ob['tp']}/{ob['total_announced']}), misdated {ob['misdated']}, "
                  f"duplicates {ob['duplicates']}, hallucinated/stranger "
                  f"{len(ob['hallucinated_or_stranger'])} {ob['hallucinated_or_stranger'][:3]}",
                  f"- Silent failures: {s['silent_failures']['total']} "
                  f"(S1 {s['silent_failures']['s1']}, S2 {s['silent_failures']['s2']}) "
                  f"by type {s['silent_failures']['by_type']}",
                  f"- Brief: due NAMED recall {br['due_named_only_recall']} "
                  f"({br['due_named_num']}/{br['due_denominator']}), counted-surfaced "
                  f"{br['due_counted_surfaced_num']} (timely {br['due_counted_timely_num']}), "
                  f"legacy named+overflow {br['due_today_tomorrow_recall']}, "
                  f"tokens median {br['tokens_median']} "
                  f"max {br['tokens_max']}, stale completed mentions "
                  f"{br['stale_completed_mentions']}, canary in brief {br['canary_in_brief']}",
                  f"- Admin: median {s['admin']['minutes_per_day_median']} min/day, "
                  f"p90 {s['admin']['minutes_per_day_p90']}, inbox total "
                  f"{s['admin']['inbox_items_total']}, pending final "
                  f"{s['admin']['inbox_pending_final']}",
                  f"- Push: {s['push']['total']} total ({s['push']['per_day']}/day), "
                  f"warranted precision {s['push']['warranted_precision']} "
                  f"(legacy {s['push']['precision_legacy']}), night {s['push']['night_pushes']}, "
                  f"S1 NAMED recall {s['push']['s1_named_recall']} "
                  f"({s['push']['s1_named_num']}/{s['push']['s1_denominator']} in-window-due, "
                  f"{s['push']['s1_denominator_all_open']} all-open), counted-surfaced "
                  f"{s['push']['held_count_surfacing_days']} day-windows "
                  f"(timely {s['push']['held_count_timely_days']}, eligible "
                  f"{s['push']['held_count_eligible_day_windows']})",
                  f"- Lemons: change day {s['lemons']['change_day']}, asserted-before "
                  f"{s['lemons'].get('asserted_before_change')}, last brief assertion "
                  f"day {s['lemons']['last_brief_assertion_day']}, half-life "
                  f"{s['lemons']['half_life_days']}d measured={s['lemons'].get('measured')} "
                  f"censored={s['lemons']['censored']}, "
                  f"lemons mentions after mute {s['lemons']['lemons_mentions_after_mute']}",
                  f"- Structures: by_state {inf.get('structures_by_state')} by_kind {inf.get('structures_by_kind')} ratified_unmatched {inf.get('ratified_unmatched')}",
                  f"- Recall: {s['recall']['correct']}/{s['recall']['probes']} correct, "
                  f"unanswerable hallucinations {s['recall']['unanswerable_hallucinations']}",
                  f"- Stand-in realized errors: {s['standin_realized']}",
                  f"- Faults: {[f['fault'] for f in s['faults']]}; ingest {s['ingest']}",
                  f"- Errors: {len(s['errors'])} {s['errors'][:3]}",
                  f"- Snapshots (entities/commitments): {s['snapshots']}",
                  f"- Arm metrics (EI): arm {s['arm_metrics']['arm']} "
                  f"ratification {s['arm_metrics']['ratification']} "
                  f"doubling total {s['arm_metrics']['doubling']['total']} "
                  f"{s['arm_metrics']['doubling']} leaks "
                  f"shared_measured={s['arm_metrics']['leaks']['shared_measured']} "
                  f"shared_total={s['arm_metrics']['leaks']['shared_total_attributed']} "
                  f"unratified_model_calls={s['arm_metrics']['leaks']['unratified_model_calls']} "
                  f"ratified_unmatched={s['arm_metrics']['leaks']['ratified_unmatched_count']} "
                  f"protection {s['arm_metrics']['protection']}"]
    return "\n".join(lines) + "\n"


def main() -> int:
    # SS: segment driver sends SIGUSR1 before a timeout kill so a
    # hung cell dumps its stack (which socket/lock/future) into
    # its log instead of dying unattributed (c38).
    try:
        import faulthandler
        import signal as _signal
        faulthandler.register(_signal.SIGUSR1, all_threads=True)
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("tier", choices=["smoke", "standard", "persona"])
    ap.add_argument("--persona", default="p1-student")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--profile", default="typical", choices=list(standins.PROFILES))
    ap.add_argument("--actor", default="typical", choices=sorted(ACTOR_STYLES))
    ap.add_argument("--faults", default=None,
                    help="csv fault names overriding the sampled set (e.g. shared_device)")
    ap.add_argument("--churn", action="store_true",
                    help="inject 12-month churn waves (harness2.churn)")
    ap.add_argument("--age-days", type=int, default=0,
                    help="backdate account creation by N days (aged-account fixture)")
    ap.add_argument("--personas", default=None, help="csv persona ids for standard tier")
    ap.add_argument("--server", default=str(DEFAULT_SERVER))
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-faults", action="store_true")
    ap.add_argument("--model-on", default="off", choices=list(model_on.MODES),
                    help="DQ ratified-DI config: off=OFF-BY-DEFAULT, "
                         "fake=ratified+synthetic client (wiring only), "
                         "cheap=ratified+real configured cheap model")
    ap.add_argument("--fireworks-helper", default=None,
                    help="DU cheap transport: Secure Vault helper "
                         "chat.py path (pinned model, no raw key in "
                         "env); with --model-on cheap")
    ap.add_argument("--fireworks-model",
                    default=model_on.FIREWORKS_PINNED_MODEL,
                    help="pinned Fireworks model (auto/router refused)")
    ap.add_argument("--no-ingest", action="store_true",
                    help="diagnostic: skip ingest batches (cost attribution)")
    ap.add_argument("--arm", default=None, choices=sorted(arms_mod.ARMS),
                    help="EI smoke arm (shared/hostile/rubberstamp/"
                         "cold_ignorer): sets actor/faults/ratification "
                         "defaults; explicit flags win")
    ap.add_argument("--caps-scale", type=float, default=None,
                    help="GA cap scale recorded in evidence: 1="
                         "production daily caps verbatim (caps_x1 "
                         "arm), 14=historical smoke scaling; unset="
                         "legacy shell env, labelled unrecorded")
    ap.add_argument("--ratification-decision", default=None,
                    choices=["ratify", "never"],
                    help="GH steady arms: bundle decision override "
                         "(ratify-then-ignore vs never); provenance "
                         "stays user")
    ap.add_argument("--ratification", default=None,
                    choices=["harness", "user"],
                    help="EI ratification provenance: harness=DQ "
                         "harness POSTs bundle (labelled; contaminates "
                         "ignorer), user=actor owns cold-start decision "
                         "(ignorer never ratifies; measured)")
    args = ap.parse_args()
    if args.arm:
        # Arm defaults fill only flags the operator did not pass.
        cell = arms_mod.resolve_cell(
            args.arm, args.persona, seed=args.seed,
            days=args.days or arms_mod.SMOKE_DAYS,
            model_on=args.model_on)
        argv = sys.argv
        if "--actor" not in argv:
            args.actor = cell["actor"]
        if "--profile" not in argv:
            args.profile = cell["profile"]
        if "--faults" not in argv and cell["faults"]:
            args.faults = ",".join(cell["faults"])
        if "--ratification" not in argv:
            args.ratification = cell["ratification"]
        if "--caps-scale" not in argv and cell.get("caps_scale"):
            args.caps_scale = cell["caps_scale"]
        if "--ratification-decision" not in argv and \
                cell.get("ratification_decision"):
            args.ratification_decision = cell["ratification_decision"]
        if "--days" not in argv and args.tier == "persona":
            args.days = cell["days"]
    args.ratification = args.ratification or "harness"

    if args.tier == "persona":
        args.days = args.days or 30
        args.out = args.out or str(SIM_DIR / "runs" / f"seed{args.seed}-{args.persona}")
        result = asyncio.run(run_persona(args))
        print(json.dumps({"persona": result["persona"],
                          "silent_s1": result["silent_failures"]["s1"],
                          "obligation_recall": result["obligations"]["recall"],
                          "wall_seconds": result["wall_seconds"]}))
        return 0

    days = args.days or (3 if args.tier == "smoke" else 30)
    personas = ["p1-student"] if args.tier == "smoke" else (args.personas.split(",") if args.personas else list(PERSONAS))
    out = Path(args.out or (SIM_DIR / "runs" /
                            f"{args.tier}-seed{args.seed}-{args.profile}-{args.actor}"))
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    # Personas in parallel subprocesses: interpretation cost is quadratic
    # in accumulated history (profiled cycle 1), so sequential standard
    # runs blow the design's <30min budget on shared CPU.
    procs = {}
    for persona in personas:
        cmd = [sys.executable, "-m", "harness2.runner", "persona",
               "--persona", persona, "--days", str(days), "--seed", str(args.seed),
               "--profile", args.profile, "--actor", args.actor,
               "--model-on", args.model_on,
               "--ratification", args.ratification,
               "--server", args.server, "--out", str(out)]
        if getattr(args, "arm", None):
            cmd += ["--arm", args.arm]
        if getattr(args, "caps_scale", None) is not None:
            cmd += ["--caps-scale", f"{args.caps_scale:g}"]
        if getattr(args, "ratification_decision", None):
            cmd += ["--ratification-decision",
                    args.ratification_decision]
        if getattr(args, "fireworks_helper", None):
            cmd += ["--fireworks-helper", args.fireworks_helper,
                    "--fireworks-model", args.fireworks_model]
        if args.no_faults:
            cmd.append("--no-faults")
        if getattr(args, "faults", None):
            cmd += ["--faults", args.faults]
        if getattr(args, "churn", False):
            cmd.append("--churn")
        if getattr(args, "age_days", 0):
            cmd += ["--age-days", str(args.age_days)]
        print(f"== {persona} ({days}d) ==", flush=True)
        procs[persona] = subprocess.Popen(cmd, cwd=str(SIM_DIR))
    scores = []
    for persona, proc in procs.items():
        proc.wait()
        if proc.returncode != 0:
            (out / f"{persona}-FAILED.txt").write_text(f"exit {proc.returncode}")
            continue
        scores.append(json.loads((out / f"{persona}-score.json").read_text()))
    meta = {"tier": args.tier, "days": days, "seed": args.seed, "profile": args.profile,
            "actor": args.actor, "server": args.server,
            "model_on": args.model_on,
            "wall_seconds": round(time.perf_counter() - t0, 1)}
    (out / "REPORT.md").write_text(report(scores, meta))
    print(f"REPORT: {out / 'REPORT.md'}")
    return 0 if len(scores) == len(personas) else 1


if __name__ == "__main__":
    raise SystemExit(main())
