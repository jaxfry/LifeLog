# Subject partitions and walls

One account can hold several subjects: the owner (self), a baby, a parent,
a client. A subject is who a partition of records is *about*, distinct
from the account owner who operates LifeLog.

## Rules

1. **NULL is self, never everyone.** `subject_id IS NULL` on
   captures/events/commitments/search documents is the owner-self
   partition. Legacy rows and legacy grants (empty `subject_ids`,
   `scope_all_subjects=false`) stay self-only when a proxy partition
   appears — adding a subject never retroactively widens a grant.
2. **Consent precedes content.** A non-self subject starts `pending`:
   no assignment, grant, or brief until consent is recorded with a basis
   (`subject_direct`, `guardian`, `legal_proxy`, `contract`).
3. **Sealing is immediate.** Revoking consent or ending a subject
   revokes client grants naming it, deletes its wake-brief grants, stops
   assignment, and removes it even from all-subjects grants (resolved
   against live consent on every request). Owner export (handover) and
   partition erase remain available after sealing.
4. **Unknown belongs to nobody.** `subject_kind='unknown'` rows with no
   partition are in no brief/export, self included.
5. **Fail closed where untagged.** Claims, threads, user context,
   timeline aggregates, and spoken proposals carry no subject tag yet.
   Behind an active wall they are emptied/denied for non-all-subjects
   grants rather than borrowed across partitions. The per-subject brief
   reads only partition-tagged captures/commitments.

## Surfaces

- Owner API: `GET/POST /api/v1/subjects`, `POST /subjects/{id}/consent`,
  `POST /subjects/{id}/revoke-consent`, `POST /subjects/{id}/end`,
  `POST /subjects/assign`, `GET /subjects/{id}/export` (step-up),
  `DELETE /subjects/{id}/partition` (step-up).
- Client grants: `subject_ids` / `scope_all_subjects` (step-up) at issue;
  MCP brief/search/commitments/inspect/remember/propose enforce the wall;
  timeline and user-context fail closed as above.
- Wake briefs: `subject_id` on issue; question and answer must both sit
  in the grant's partition, re-checked at read time.
- Captures: `subject_id` on note/draft create and attribution PATCH
  (consent-checked; search projections follow the partition).

## Known remainder

Derived claims/readings/threads/open-loops are not subject-tagged, so
per-subject export/erase cover tagged rows + projections and say so in
the export manifest. Whole-account export remains the owner's exit and
includes every partition. Web/iOS subject UI is not built; the API is
the surface. Migration `057_subject_partitions`.
