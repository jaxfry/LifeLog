# CE — Security/privacy residuals (cycle 15)

Branch `mega/impl-ce` on integration-14 `8f9207f`. Local/synthetic
only, nothing pushed. Inputs: R06 blockers 1/2/5/6, R10 blockers
1/3/4, AY/AW/AL/BF/BU reports. No privacy weakening; every default
below moved toward fail-closed, plaintext/legacy paths survive only
as explicit opt-ins.

## 1. Whole-life export: encrypted by default (R06-2, AL remainder)

AL shipped encryption as an option and left "default" to
integration. CE makes it the default, account + subject export:

- Omitting `encrypted` now REQUIRES a passphrase
  (`X-LifeLog-Export-Passphrase`) and returns `.llenc`; no
  passphrase = loud 400, never a silent plaintext downgrade.
- Plaintext ZIP survives for anti-lock-in only as a double opt-in:
  `?encrypted=false&confirm_plaintext=true`. `encrypted=false`
  alone refuses. Resolution is one tested helper
  (`resolve_export_encryption`), step-up still checked first, so a
  passphrase is never a substitute for password confirmation.
- Every account export is audit-logged content-free
  (`account_exported`, encrypted/plaintext_confirmed flags) — export
  itself was previously unaudited.
- Web: Settings + SubjectsPanel prompt for an export passphrase
  (12+, re-entered in Settings), download `.zip.llenc`.
- Existing plain-export test callers updated to the explicit opt-in
  (9 files, mechanical); integration-9's "plain is default" comment
  corrected.

## 2. Forget residue verification receipt (R06-2, R10-3)

Forget previously asserted + disclosed; now it proves, per delete:

- `verify_forget_residue` re-scans every owner-scoped copy class the
  scrub covers (captures, commitments, claims, search docs,
  conversation turns, all `_GENERIC_SCRUB` classes: raw logs,
  events, summaries, timeline, notifications, review items,
  user-context, inferred structures, open loops, AI usage,
  derivation runs, ask ledger) for the forgotten needles and returns
  a content-free receipt: `verified`, `classes_checked`,
  `residual_rows` per class, `residual_total`. Matched text is
  never echoed.
- No distinctive needle => `verified: None` (unmeasurable), never a
  false pass.
- Wired into capture-delete report (`residue_verification`) and
  commitment forget (captures excluded there — kept by design, now
  disclosed as `source_capture_retained` instead of hidden).
- Still disclosed, not claimed: paraphrase without lineage/token,
  provider-side copies, prior exports/backups, tombstone hashes.

## 3. Extension sandbox same-uid mitigations (R06-1, AY remainder)

AY's honest residual stands (same uid can read server-readable
files + use network; dedicated worker user/container is the
structural fix). CE shrinks what a hostile extension can steal:

- **Long-lived credentials never cross.** `refresh_token`,
  `client_secret`, `oauth_client_secret` are stripped in
  `sandbox_secrets()` even if a manifest declares them; the broker
  refreshes in the parent, pollers get at most the short-lived
  access token. Classroom's mint-in-sandbox path deleted (loud
  reconnect error instead); its test rewritten to pin that.
- **Capability scoping is now default for bundled extensions.**
  `secret_keys: None` = undeclared/legacy, `[]` = declared none
  (previously indistinguishable). All 15 bundled manifests declare:
  gmail/calendar/spotify/classroom/canvas `["access_token"]`, steam
  `["steam_api_key"]` (found via SDK poller audit), rest `[]`.
- Proxy credentials stripped from child env; normalizers get no
  proxy env at all (no network plumbing for a pure transform).
- Child umask 077 + `RLIMIT_AS` (2 GiB default, env-tunable).

## 4. Egress ledger visibility (R10-1)

BF/BU wrote `model_egress` rows before each call; nothing surfaced
them. New `GET /account/egress` (`services/egress_ledger.py`):
totals, remote vs local, by purpose/provider/model, bytes/items,
excluded-before-egress counts, withheld/queued counts, last egress,
recent rows with detail keys re-whitelisted on the way out (a lane
cannot leak content through the ledger surface), AIUsage totals for
the legacy path, and an explicit `coverage` statement: packet-
ledgered lanes named; legacy interpretation/embedding/chat is
usage-accounted only (no pre-egress packet hash) — named as a gap,
not hidden; connector-provider traffic and provider retention
named out of scope. `accountAPI.egress()` added web-side; no UI
panel yet.

## 5. Session/grant revocation: revoke-all panic button (R06-5)

Each credential class had its own revoke; password change left
grants + device keys live. New step-up-gated `POST /revoke-all`
(3/min): sessions (refresh revoked + token epoch bumped), every
client grant via `revoke_grant` (staged proposals invalidated),
every device key deactivated, content-free audit
(`all_access_revoked`), counts returned, idempotent. Source
connections/secrets untouched (per-source disconnect may erase).
Presenting session dies too. MFA/second factor remains unbuilt —
step-up is still password-only; named, not papered over.

## 6. Sealed derived data (R06-6, AY remainder)

AY retired sealed Inbox cards; pending **notifications** about a
sealed partition still fired with title/body. `_seal_grants` now
also cancels + scrubs pending notifications linked by commitment
or payload subject/commitment (`notifications_cancelled` in the
seal result). Inference already excludes non-self subjects;
summaries/threads remain untagged types (AY remainder, unchanged).

## Tests

- New `tests/test_ce_security_residuals.py` (10 tests, all passed): export
  default/refusals/opt-in/audit, subject export default, residue
  receipt clean/dirty/unmeasurable + commitment receipt, sandbox
  secret stripping matrix, bundled-manifest declaration audit,
  proxy strip + normalizer offline, egress summary content-free
  whitelist, revoke-all (step-up refusal, grants/devices/sessions,
  idempotent), sealed notification cancellation.
- Classroom mint test rewritten; plain-export callers updated.
- Ruff clean on all touched Python files. (uv absent in VM; tests
  run with loop-wt-c venv python, synthetic SQLite.)
- Regression: AL forget/export + integration-9 + classroom + AY
  residuals **22 passed**; subject walls Y + extensions +
  security-G **26 passed**. Full suite is integration's job.

## Honest remainders (structural, for reviewers)

- Sandbox is still same-uid process isolation, not a uid/fs/network
  jail. Dedicated worker user/container + egress firewall remain
  the real fix; CE only shrinks stealable value (short-lived token,
  declared keys, no proxy creds).
- Legacy interpretation egress is usage-accounted, not packet-
  ledgered; exact-payload audit does not cover it yet. No
  local-only mode proof, no per-source never-leaves enforcement
  test (R10 flip items still open).
- Forget verification proves absence of distinctive needles in
  scanned classes; paraphrase/provider/backup residue remains
  disclosed-only. Verification scan is a Python pass over owner
  rows (forget is rare); index-backed selection is future work.
- No MFA; step-up password-only for export/grant/revoke-all.
  Per-account/per-grant rate limits, login timing, docs/compose
  hardening (R06-5) untouched this lane.
- Export passphrase loss = export loss (by design, stated in UI);
  no recovery escrow. Plaintext opt-in remains available to an
  owner who confirms twice — a stolen session + password still
  exports plaintext; that is the anti-lock-in trade, now explicit
  and audited rather than default.
- Egress ledger has an API + client helper, no web panel yet.
- Everything synthetic/local; no live provider, PG, or lived proof.
