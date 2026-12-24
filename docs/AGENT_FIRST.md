# Agent-First Layer (experiment/agent-first-2026-12-24)

LifeLog lets you stop remembering things without worrying that they'll be
forgotten. It is the system that holds your context, so every device, agent,
and future version of you starts already knowing your life instead of
starting from zero. It is not a chat-memory layer (it collects from life itself),
not a productivity app. Usefulness = continuity. Anti-lock-in is core
identity: incumbents can't build this because it breaks their lock-in
business model. The agent is a client of LifeLog; Solace is the second
client. Two clients that both know you proves the knowing lives in LifeLog.

## What this layer adds

- **Context compiler** — `GET /api/v1/brief?moment=wake` (client token) and
  `GET /api/v1/brief/owner` (owner JWT). Tiered relevance: ambient state,
  moment brief, pull tools. Default budget **800 tokens** (chars/4 estimate,
  enforced by trimming lowest-salience items; demo brief measured 103 tokens with two deadlines).
  Facts surface unprompted only above a salience bar; salience decays with a
  30-day half-life; suppressed facts never surface (the lemons guard).
  Every item cites its source (`[C:id]`, `[E:id]`, `[F:id]`).
- **Scoped revocable client tokens** — `POST/GET/DELETE /api/v1/client-tokens`.
  A client gets only granted Life Areas + data classes
  (commitments/events/facts); unlinked or private-policy targets are
  invisible, including via briefs. Revoke = stranger again.
- **Homework photo loop** — `POST /api/v1/homework/ingest` with OCR text
  (from the artifact OCR pipeline or directly) creates suggested
  commitments + Inbox review items; accept (with corrections) in the Inbox
  plans them and schedules a nudge; they surface in the wake brief.
  `POST /api/v1/notifications/deliver-due` delivers the in-app outbox;
  push/email/webhook are adapters behind that seam. Delivery is automatic: a 1-minute scheduler job delivers due in-app notifications, so accepting a homework deadline is the last administrative step.
- **General agent tools** — `GET /api/v1/agent/tools`,
  `POST /api/v1/agent/tools/{name}`: `read_brief`, `search_context`,
  `write_commitment`, `suppress_fact`, `notify`. Few and powerful;
  guardrails (scoping, citations, audit, reversibility) at the edges.
- **One bounded proactive action/day** — `POST /api/v1/proactive/run`,
  gated by `LIFELOG_PROACTIVE_ENABLED`, bound enforced via audit log.
- **Export + forget** — `GET /api/v1/export` (JSON, `lifelog-export-v1`),
  `POST /api/v1/forget` (propagating delete for commitments/captures).

## Demo

```bash
cd server
python scripts/demo_agent_first.py   # no server/LLM needed
# Solace against a running server:
LIFELOG_URL=http://localhost:8000 LIFELOG_CLIENT_TOKEN=llc_... \
  python scripts/solace_simulator.py
```

## Honest limits

- Homework extraction is deterministic over OCR text; wiring capture
  completion to auto-ingest is the next seam.
- Notification delivery is real for `in_app`; other channels are adapters
  not yet built.
- Brief relevance is heuristic (due window, recency, salience), not learned.
