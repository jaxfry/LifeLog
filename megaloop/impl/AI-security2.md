# LifeLog Megaloop CYCLE8 AI — security 5/6/11 + session revocation

Branch `mega/impl-ai`, base tip `63921f0` (integration-7). Local/synthetic
only, nothing pushed. Closes the FINAL-c7 named residuals: finding 5
(superuser cross-owner device power + extension upload), finding 6
(link/policy target ownership), finding 11's `/ingest` extension spoof,
and finding 3's residual (no logout/session revocation, no password
change, refresh-rotation race) plus its bcrypt 72-byte item from 11.

## Finding 5 — superuser device power + extension upload

- `app/api/devices.py`: superuser is a role, not cross-owner ownership.
  List is owner-filtered; get/patch/delete/rotate-key go through
  `_owned_device`, so another owner's device — and an unowned legacy
  device (`user_id NULL`) — is indistinguishable from nonexistent
  (404). A superuser can no longer rotate another owner's device key
  into their own hands. Register already bound the device to the
  caller; it now also accepts `allowed_extension_ids` pre-binding
  (PATCH can widen/narrow it, owner-only like everything else).
- `app/api/extensions.py` upload, rewritten:
  - No filesystem path is ever derived from the client filename (the
    old `temp_{file.filename}` in the CWD is gone; private
    `mkstemp` file, always removed).
  - Caps before extraction: 25 MB archive, 1000 members, 25 MB/member,
    100 MB total uncompressed, 1 MB manifest; streamed copy enforces
    the cap while writing, not just from zip headers.
  - Members rejected: absolute/backslash/drive/`..` paths, symlinks,
    duplicate target paths; resolved-path containment kept.
  - Extracts into a staging dir inside the extensions root and swaps
    (old moved aside, staging into place, restore on failure), so a
    hostile/malformed archive no longer destroys the installed
    extension — the old code `rmtree`'d the target before validating
    members. 500s no longer leak `str(e)`.
  - Residual, unchanged and named: extensions still run in-process.
    Upload is superuser-only; sandboxing third-party extensions is a
    separate project, still a blocker before accepting untrusted code.

## Finding 6 — link/policy target ownership

- `app/services/context.py`: new `resolve_target_owner` /
  `target_owned_by` mapping every linkable kind (capture, event,
  raw_log, file, commitment, evidence, claim, entity, relation,
  source_connection, review_item, reading/summary, daily/timeline/
  session, conversation/user_context, open_loop, inferred_structure,
  search_document, school kinds, …) to its row's owner; ownerless
  kinds (evidence_span, content/artifact_chunk, conversation_turn)
  resolve through their parent row.
- API boundary is strict: `POST /life-areas/{id}/links` and
  `PUT /memory-policies` require a known kind owned by the caller.
  Foreign, nonexistent, and unknown-kind targets return the identical
  404 (no existence oracle) and write nothing.
- Service layer (`link_target`, `set_policy`) refuses proven
  cross-owner targets with `ValueError`, so internal propagation
  (copy_context/copy_policy/rescope) cannot carry a scope across
  owners either. Unknown-kind / not-yet-existing / legacy-unowned
  targets remain allowed internally — pipelines legitimately pre-link
  synthetic kinds — but they can no longer be created from the API.

## Finding 11 — `/ingest` extension spoof (device→extension binding)

- `devices.allowed_extension_ids` (migration 058, backfilled from each
  device's distinct raw-log `extension_id` history, so existing
  multi-extension collectors keep working; verified upgrade/backfill/
  downgrade on an ephemeral DB).
- `/ingest` rejects (403, with the owner remedy named) any extension
  the device is not bound to — an iOS key can no longer write as
  `com.lifelog.gmail`. Owners pre-bind at register or PATCH.
- An unbound device (no history, no pre-bind) TOFU-binds the first
  extension it ingests as, preserving single-extension clients
  (iOS/macOS) with zero setup. Named residuals: pre-binding is the
  way to close the first-use window, and two concurrent first ingests
  as different extensions can both pass before either bind lands
  (last bind wins; subsequent spoofs are rejected).

## Finding 3 residual — logout / session revocation / password change

- `users.token_version` epoch (migration 058): access tokens carry
  `tv`; `get_current_user` rejects a stale epoch immediately instead
  of at JWT expiry. Legacy tokens without `tv` read as 0, so the
  upgrade itself logs nobody out; the first revocation kills them.
- `POST /logout` (authenticated): revokes all refresh tokens + bumps
  the epoch — the server-side kill switch a stolen token lacked.
- `POST /token/revoke`: single refresh-token revoke (single-device
  logout, works after access expiry), idempotent/oracle-free 204.
- `POST /password/change`: current password required, rehashes,
  revokes every session, returns a fresh pair for this device.
- Refresh rotation is atomic (`UPDATE … WHERE revoked=false`, exactly
  one concurrent winner; loser 401) — rotation race closed.
- Reuse detection: presenting an already-*rotated* (unexpired)
  refresh token nukes all of the user's sessions (theft signal).
  `refresh_tokens.revoked_reason` distinguishes rotated vs
  logout/password-revoked, so presenting a logged-out token does not
  nuke the owner's other devices.
- bcrypt (finding 11 item): >72-byte passwords are SHA-256 pre-hashed
  before bcrypt, so passwords differing only after byte 72 no longer
  collide; legacy truncated hashes still verify once so those users
  can sign in and rotate. Short passwords keep the historical form.
- Still open from 11, untouched: no MFA, per-IP rate limits,
  docs/compose exposure.

## Tests

New `server/tests/test_security_impl_ai.py` (9 tests): cross-owner
device 404s + victim key untouched + own rotate works; upload
hostile-filename/traversal/absolute/symlink/duplicate/no-manifest/
non-zip with installed copy surviving; link+policy foreign/
nonexistent/unknown 404 with nothing written + service-layer refusal;
ingest TOFU-bind → spoof 403 → owner-widen → OK; register/PATCH
pre-bind; logout kills access+refresh and logged-out replay doesn't
nuke a fresh login; rotated-reuse nukes all sessions; single-token
revoke isolation; password change revokes + old password dead;
bcrypt long-password non-collision.

- New suite: **9 passed**.
- Regression lanes: auth/device/extensions/context/security-G/
  timezone/audit/perf-skew **54 passed**; c3 packs + integration-7 +
  ownership + school + captures **70 passed**.
- Migration 058 upgrade/backfill/downgrade proven on ephemeral SQLite
  (JSONB variant); PG chain re-proof left to verify (058 is additive
  columns + data backfill only).
- Ruff clean on all touched files. Full suite not re-run this lane.

## Compatibility notes

- Unowned legacy devices are now invisible/unrotatable via the API
  (fail-closed); assign an owner in the DB to manage one.
- API link/policy writes for legacy unowned rows (e.g. ownerless
  entities) now 404; internal pipeline linking is unaffected.
- Clients should call `/logout` or `/token/revoke` on sign-out and
  expect other devices to be signed out after password change or
  refresh-reuse detection. No client changes required to keep working.
