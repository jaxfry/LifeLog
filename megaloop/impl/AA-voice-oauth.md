# Megaloop CYCLE5 IMPL AA — voice ask + OAuth callback + shape wiring

Branch `mega/impl-aa`, base `ed858e9` (integration-4). Local/synthetic
only, nothing pushed. No migration (shape cards ride `ReviewItem`
payload; voice ask is read-only).

Closes three named gaps: REAUDIT-c3 item 8 (Voice Ask), Q/W gap
(OAuth browser GET callback), V gaps (shape extraction not wired into
capture processing/inbox; dismissing a shape proposal had no tombstone).

## 1. Voice Ask surface API

- `POST /api/v1/voice/ask` (owner JWT, 60/min, no-store) —
  `app/api/voice.py` + `app/services/voice_ask.py`.
- Push-to-talk transcript in (`{question, life_area_id?}`; wake phrase
  stripped), one short speakable line out (≤480 chars) quoting the
  best-matching sentence from the owner's own records verbatim, framed
  as a quote — deterministic and model-free, so it works with no LLM
  configured and cannot paraphrase evidence into a claim it does not
  make. Up to 2 citations + the same `why_now` source-ref shape spoken
  proposals carry, so "why?"/"show me" resolve to the same evidence.
- No match → plain abstention ("I don't have anything saved that
  answers that"), never a guess. Suppressed topics are filtered before
  speaking (voice is broadcast; "stop mentioning X" holds here as in
  the brief). Owner-initiated pull: no ask-ledger charge, never chains
  a question (`next_proposal: null`). Audit row is content-free
  (counts/confidence only, never question or answer text).
- Scope honesty: owner-authenticated app surface. A Solace/`llg_`
  grant variant is not built (ratification grants stay proposals-only);
  spoken ratification itself is unchanged on `/clients/proposals/*`.

## 2. OAuth browser GET callback

- `GET /api/v1/sources/{connection_id}/oauth/callback?code&state`
  (30/min) — the provider redirect target. No owner JWT (a redirect
  cannot carry one); authorization rests on the same single-use,
  10-minute state (hash-verified) + PKCE checks as the authenticated
  POST callback, which remains for clients capturing code+state.
- Returns a minimal HTML landing page (connected / not completed,
  work-or-school-account consent note on denial), `no-store` +
  `Referrer-Policy: no-referrer`; code/state/tokens never echoed.
  Replay after success → 400 (pending consumed, as on POST).
- Provider denial (`?error=access_denied&state=…`) goes through new
  broker `fail_oauth`: pending consumed only when state verifies (a
  guessed connection id cannot cancel a legitimate flow), connection
  flips to visible `error` + reconnect message — never silent limbo.
- `oauth/start` response now names `browser_callback_path` so clients
  register the right redirect URI.

## 3. Shape extraction wired into capture processing / inbox

- `interpret_quick_note` (the capture-processing path for note text,
  captions, preserved note events) now surfaces each extracted shape
  as one Inbox `ReviewItem` (`kind="shape_proposal"`, deterministic
  uuid5 source id per proposal key, evidence quote as summary,
  accept/dismiss choices). Proposal-only: nothing tracked until the
  owner accepts. Other-actor captures stay quarantined.
- Ask-ledger: `shape_proposal` charges the commitment class, so an
  over-budget card stays pending-but-invisible until budget frees —
  deferred, not lost, not flooding.
- Inbox accept ratifies through the same server-side re-extraction as
  the scan UI (payload shape never trusted); accepting anywhere
  retires the pending card. Shape cards are also voice-ratifiable
  (`RATIFIABLE_KINDS`, obligation view, commitment ask class).
- **Dismiss tombstone**: dismissing (Inbox decision, or new
  `POST /anylife/shape-proposals/dismiss` from the scan UI) leaves the
  ReviewItem as tombstone. Rescan filters it, reprocessing never
  resurrects it, and accepting a dismissed proposal via the scan
  endpoint is a 409. Tombstone status is refreshed from DB before
  checks, so a stale identity-map copy cannot resurrect it either.
- Still not covered (unchanged from V): OCR/transcript-only text
  (extraction reads capture `text_content`), non-English patterns,
  rota/swap shape.

## Tests

- New `server/tests/test_voice_oauth_shape_aa.py` — **8 passed**:
  wake-phrase normalization; voice ask quotes evidence + citation +
  why-now + no-store; abstention on unknown and on suppressed topic;
  browser GET callback connects (mock transport), leaks no
  code/state/token, replay 400; denial is visible + state-gated
  (forged state cannot cancel, legit denial consumes + error state);
  shape card arrives from note capture → Inbox → accept tracks shaped
  commitment, reprocessing idempotent; dismiss tombstone blocks
  rescan, reprocessing, and scan-accept; dismiss endpoint without a
  prior card + other-actor quarantine.
- Adjacent regressions: `test_anylife_surface` +
  `test_connectors_phase1` + `test_ratification` + `test_amendments`
  — **52 passed**. Ruff clean on all touched files.
- Run with the `experiment` worktree venv (no `uv`/venv in this
  worktree, as in prior lanes). Full suite not run; synthetic/mock
  only — no live OAuth provider, no real-device voice check.
