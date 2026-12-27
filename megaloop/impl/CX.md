# CX — Self-serve account creation + recovery (cycle 16)

Branch/worktree `mega-impl-cx` on `945a30a`. Local/synthetic only,
nothing pushed. Inputs: REAUDIT-c16 items 1/27 + ranked fix 6
("Welcome keeps your photo, but you still need a username and
password someone else created"), CJ welcome-draft contract, CE
security residuals (login timing, step-up). Design doc:
`docs/ACCOUNT_RECOVERY.md`.

## What a person meets now

- **Welcome receipt** offers "Create my account and add this"
  (primary) beside "I already have an account — sign in". The
  "account was made when this LifeLog was set up" copy is gone;
  helper boundary now covers password **and** recovery codes.
- **Login** shows "No account yet? Create your own" only when the
  server says signup is open, plus "Forgot your password?" →
  `/recover`. No pre-made-account dead end.
- **`/create-account`** (big type): username + passphrase (12+,
  typed twice), helper look-away boundary, waiting welcome draft
  named-not-quoted ("kept on this device… adds … once"). Closed
  signup says so plainly with no dead form. Success → recovery
  codes screen → Continue ingests the draft exactly once via the
  CJ path (`completeWelcomeDrafts`), receipt banner as before.
- **Codes screen** (shared signup/Settings): 8 codes, shown once,
  copy/download, "anyone with a code + username can reset" stated,
  Continue gated on "I have saved these codes".
- **`/recover`**: username + one code + new password; honest
  no-email copy; lost-codes boundary (only whoever runs the
  server can reset, out of band; nobody reads memories to verify
  identity); success states codes remaining + other devices
  signed out.
- **Settings → Your Data**: recovery-codes panel — remaining
  count, step-up-gated fresh set, old-batch-burns warning before
  the password prompt.

## Backend (fail-closed)

- `SELF_SERVE_SIGNUP_ENABLED=false` default. Signup open only on
  **first-run bootstrap** (zero accounts → owner creates own
  account, superuser of own instance; Postgres advisory lock
  serializes concurrent bootstrap claims) or explicit operator
  opt-in (family instance; never mints superuser). Existing
  populated instance + default config = 403, door hidden.
- `GET /signup/status` (boolean only), `POST /signup` 201
  (3/min/IP), `POST /recovery/reset` (3/min), `GET
  /recovery/codes/status`, `POST /recovery/codes/regenerate`
  (step-up, 3/min). Migration `061` (`recovery_codes`).
- **Recovery codes**: 8 × 12 chars, 31-symbol no-lookalike
  alphabet (~59 bits), `XXXX-XXXX-XXXX`, shown once, SHA-256
  hash-only at rest, burned atomically on use, wholesale-burned
  on regeneration. Pre-CX accounts have none until owner makes a
  set in Settings.
- **Enumeration-safe**: taken vs reserved username = identical
  409 words; recovery unknown-user/wrong/used/other's code/
  inactive = identical 401, new-password bcrypt computed before
  checks; login verifies dummy hash for unknown users (CE timing
  residual closed). Username normalized lowercase, sign-in
  case-insensitive (exact-match first for legacy accounts).
- **Password policy** shared by signup/recovery/change: 12+,
  not username, small common-password denylist, no composition
  rules. Reset/change revoke all sessions (epoch bump).
- Audit (content-free): `account_created_self_serve`,
  `password_reset_via_recovery_code`, `recovery_codes_regenerated`.
- **No email reset endpoint exists** (pinned by test); no fake
  flow anywhere. `.env.example` documents the gate + warning.
- Web 401 interceptor exempts `/signup` + `/recovery/reset` so a
  wrong code is shown on-page, not a redirect to login.

## Tests

- Backend `tests/test_cx_self_serve_account_recovery.py` (10):
  bootstrap+codes hashed-at-rest+case-insensitive login, closed
  by default, operator-enabled never-superuser, non-enumerating
  refusals, policy, code reset once + sessions/password die,
  identical recovery refusals + other's code unburned,
  regenerate step-up + old batch burned, no email-reset endpoint,
  rate limits actually 429. With `test_auth_flow` +
  `test_security_impl_ai`: **23 passed**. Ruff clean on touched
  Python (loop-wt-c venv; uv absent in VM).
- Web `AccountDoors.test.jsx` (3) + Welcome + FrontDoor (login
  doors asserted): **17 passed**; `vite build` ok; eslint clean
  on touched files. (node_modules symlinked from mega-impl-cj
  for the run, removed after; nothing committed.)

## Honest remainders

- Bootstrap trust: whoever reaches a fresh instance first claims
  it. That is the self-hosted setup moment; operator should
  create the first account before exposing the server. Stated in
  `.env.example`/design doc, not solved.
- Rate limits are per-IP (slowapi in-memory); distributed
  guessing relies on code entropy + password length. No
  per-account lockout (would be a DoS/enumeration lever).
- No MFA; step-up/recovery remain password/code-only (CE named).
- Codes on paper can be photographed/stolen; UI says codes are
  keys, cannot do more.
- iOS has no signup/recovery surface (uncompiled client; web is
  the compiled door). Real-device welcome→signup→ingest unproven
  (jsdom + synthetic SQLite only), same caveat class as CJ.
- Full suite is integration's job; targeted auth/security/web
  front-door suites above are green.
