# Account creation and recovery (CX)

LifeLog has no email provider, so there is **no email password
reset** and the UI never promises one. Account creation and
recovery are designed around that fact instead of faking it.

## Creating an account

Self-serve signup (`POST /api/v1/signup`, pages `/welcome` →
`/create-account` and `/login` → "Create your own") is
**fail-closed**:

- **First run (zero accounts):** open. There is nobody to pre-make
  the first account, so its owner creates it and is superuser of
  their own instance. Concurrent first signups are serialized
  (Postgres advisory lock) so the bootstrap cannot be claimed twice.
- **After that:** closed unless the operator sets
  `SELF_SERVE_SIGNUP_ENABLED=true` (family/shared instance).
  Anyone who can reach the server could then create an account —
  only enable it on a trusted network. Self-serve accounts on a
  populated instance are never superusers.
- The sign-in/welcome pages ask `GET /api/v1/signup/status` and
  only offer the door when it is actually open; a closed instance
  says so plainly. A waiting welcome draft stays on the device
  either way and is ingested exactly once after signup/sign-in.

Usernames are normalized to lowercase (3–32 chars, letters/numbers/
`._-`); sign-in is case-insensitive for self-serve accounts.
Reserved and already-taken names return identical refusal words so
signup does not confirm which usernames exist. Passwords need
12+ characters (a passphrase beats symbols), must not be the
username, and must not be on a small common-password denylist.
Signup and recovery are rate-limited to 3/minute per IP.

## Recovery codes

At signup the owner gets **8 one-time recovery codes**, shown
exactly once (copy/download offered; paper somewhere private is
the honest default). Only SHA-256 hashes are stored
(`recovery_codes`, migration 061), so the server cannot re-show
them and a database leak does not hand out usable codes. Each
code is 12 characters from a 31-symbol alphabet with look-alikes
removed (~59 bits), grouped `XXXX-XXXX-XXXX`.

`POST /api/v1/recovery/reset` (page `/recover`): username + one
unused code sets a new password, burns that code atomically,
revokes every existing session, and returns a fresh session plus
the remaining-code count. Unknown username, wrong/used code, a
code belonging to another account, and inactive accounts all
return the identical 401, with the new password's bcrypt hash
computed before any check so timing does not separate them
(login likewise verifies against a dummy hash for unknown users).

Settings → Your Data shows how many codes remain and can make a
fresh set (`POST /api/v1/recovery/codes/regenerate`), gated by
step-up password confirmation; regenerating burns every unused
code from earlier batches, so the saved copy must be replaced.
Accounts that predate CX have no codes until the owner makes a
set there. Account creation, recovery resets, and regeneration
are audit-logged content-free.

## Boundaries (stated in the UI, not papered over)

- **Helper/assisted setup:** a helper may read pages aloud and tap
  what the owner says. They must look away for the password and
  recovery codes and keep no copies. Helping grants no account,
  no password, no memories.
- **Lost password + lost codes:** no self-serve path exists, and
  nobody can read the owner's memories to verify identity. Only
  whoever runs the server can reset the account, out of band,
  with server access. That is the whole assisted-recovery story.
- **Anyone with username + a code** can reset the password; codes
  are keys and are described that way at issue time.
- No MFA yet: step-up and recovery remain password/code-only.
