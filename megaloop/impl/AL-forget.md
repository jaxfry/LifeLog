# AL — Forget residue + encrypted export (cycle 9)

Branch `mega/impl-al`, local/synthetic only, nothing pushed.
Inputs verified: `megaloop/verify/FINAL-c7.md` finding 9 (forget/export
residue classes not re-proven absent) and `megaloop/review/R06.md`
blocker 2 (forget unproven against its residue classes; unencrypted
whole-life export ZIP with temp-file stranding; flip condition: each
class closed or disclosed at delete time, encrypted export, raw-log
payload erasure proven by test).

## Residue classes: verdict per class

| Class (FINAL-c7 9 / R06) | Verdict |
|---|---|
| Non-iOS `RawLog.payload` full text | **Closed.** `suppress_note_event` rewrote only `com.lifelog.ios` batches; now any extension shape is scrubbed recursively (matching record loses text fields, exact text copies redacted, siblings untouched). Generic scrub also redacts needles from all owner raw payloads + event data on any forget. Test-proven. |
| Paraphrased copies (needle scrubbing) | **Closed where lineage or distinctive token exists; disclosed otherwise.** Scrub extended from conversations/claims/search to memory summaries, daily summaries, timeline entries, notifications, review items, user-context, inferred-structure label/pattern, open-loop secondary fields, AI-usage, derivation runs, ask-ledger snapshots (keys scrubbed too). Lineage invalidation already withdrew summaries/timeline when edges exist. A paraphrase with no lineage edge and no distinctive token remains unprovable — now disclosed in every delete report (`residue_disclosure`). |
| Entity/measurement derivations without lineage | **Closed for sourced rows.** Cascade now deletes measurements/relations sourced from erased event/file/chunk ids (chunk-sourced relations were missed), collects their entities as orphan candidates, deletes entity-merge snapshots (name-bearing) with orphan entities, and counts entity-scoped memory summaries as lineage so a summarized entity is not falsely orphaned. |
| Shared content-addressed blobs | **Closed + disclosed.** Bug found: erasing a capture deleted a `FileAttachment` (and chunks/evidence) still linked from another capture. Shared attachments/chunks/evidence now survive for the sibling capture; blob retention via surviving attachment rows is refcounted by cleanup and counted in the report (`shared_blobs_retained`), with a disclosure line when >0. Test-proven both directions. |
| Provider-side LLM/embedding copies | **Disclosed, not closable locally.** Local LLM cache is invalidated on capture/commitment/source forget (commitment/source previously skipped it). Provider retention is named in `residue_disclosure` on capture delete, commitment forget, and source-erase receipt. |
| Unencrypted whole-life export ZIP | **Encrypted option shipped** (below). Plain ZIP remains for anti-lock-in; making encrypted the default is a product call left to integration (R06 wants default; task scoped option). |
| Export temp-file stranding on crash | **Closed.** Temp files are mkstemp 0600; encrypted flow deletes the plain ZIP immediately; each export build sweeps `lifelog-export-*` temp files older than 1h. |
| Source-erase conversation copies (found during audit) | **Closed.** Event/raw-only sources (email/calendar) had no conversation scrub; disconnect-erase now scrubs with needles from its own events/raw payloads, counts in receipt (`scrub_*`). |
| Commitment processing jobs (found during audit) | **Closed.** Jobs targeting a forgotten commitment (title in output/error) are deleted. |

## Encrypted export

- `services/encrypted_export.py`: `.llenc` container — scrypt
  N=2^17/r=8/p=1, 16-byte salt → AES-256-GCM, 1 MiB frames, nonce =
  random prefix + counter, AAD = header + frame index + final flag
  (truncation/reorder/header tamper all fail auth). Header carries
  parameters only, no content/identity. Import-side KDF bounds guard
  against crafted-header memory DoS.
- `GET /account/export?encrypted=true` + `X-LifeLog-Export-Passphrase`
  header (≥12 chars, never stored/logged) → `.zip.llenc`,
  `X-LifeLog-Export-Encryption: scrypt-aes-256-gcm`. Same option on
  subject-partition export. Step-up gate unchanged.
- `POST /account/import` accepts plain ZIP or `.llenc` (passphrase
  header); wrong passphrase = loud 400, no partial restore.
- No web UI export button exists yet, so the option is API-only.

## Tests (synthetic, loop-wt-c venv, SQLite)

- New `tests/test_al_forget_residue_encrypted_export.py`: **6 passed**
  (container round-trip/tamper/truncation/wrong-pass/short-pass;
  API encrypted export → decrypt → fresh-account restore, wrong-pass
  import 400; non-iOS raw-log erasure with sibling intact; five
  derived-copy classes scrubbed; shared attachment both directions;
  cascade measurement + merge-snapshot + orphan entity).
- Regression: escalation-guard + exit-forget + account-export **22
  passed**; ownership + adversarial-b10 + open-loops **45 passed**;
  subject-walls + security-G + grant-broker-exit **22 passed**.
- Ruff clean on all touched files.
- Full suite not re-run this lane (integration's job); no migration.

## Honest remainders

- Encrypted export is an option, not default; no web UI for it.
- Paraphrase-without-lineage, provider-side copies, prior
  exports/backups: disclosed at delete time, not erased.
- Dedup/tombstone hashes retained deliberately (anti-resurrection),
  disclosed.
- Scrub is a Python scan over owner rows per class (forget is rare);
  index-backed candidate selection remains future work.
- Entity name/alias residue when the entity survives on independent
  lineage is retained as still-known fact, by design.
