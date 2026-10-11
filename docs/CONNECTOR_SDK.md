# LifeLog Connector SDK

Ordinary source adapters use the `lifelog_sdk` package. They acquire proprietary
records and normalize them; they do not implement storage, retries, OCR,
transcription, memory, privacy, retrieval, commitments, or chat.

```python
from lifelog_sdk import PollContext, PollPage, SourceRecord


async def poll(runtime: dict) -> dict:
    context = PollContext.model_validate(runtime)
    token = context.require_secret("access_token")
    cursor = context.checkpoint_for("assignments").get("cursor")
    rows, next_cursor = await fetch_assignments(token, cursor)
    return PollPage(
        records=[
            SourceRecord.replace(
                f"assignment:{row['id']}",
                row,
                revision=row.get("updated_at"),
            )
            for row in rows
        ],
        checkpoint_stream="assignments",
        next_checkpoint={"cursor": next_cursor},
        has_more=bool(next_cursor),
    ).model_dump()
```

Use `lifelog_sdk.testing.run_poller_contract`, `validate_normalizer`, and
`assert_no_secret_echo` in connector tests. `stable_revision()` provides a
canonical content revision when a source lacks one.

Manifests may contribute optional declarative `life_areas` templates containing
vocabulary, recognition hints, cards, suggested questions, and policies. A
template never creates another memory store or bypasses base privacy policy. It
is an activation/presentation hint, not ownership of a Life Area's canonical
domain module, persistence, extraction policy, tools, or UI code.

When a first-party domain module registers a versioned observation contract,
connectors should normalize into that contract instead of writing domain models
or relying on arbitrary JSON. For example, Canvas and Google Classroom should
both emit School-owned course-section, work, submission, result, and material
observations. The School application service owns validation, reconciliation,
and changes to shared commitments.

## Included School adapters

- `com.lifelog.canvas` reads courses, assignments, files, submissions, and
  results with an encrypted access token and provider URL.
- `com.lifelog.classroom` reads active and archived student courses, coursework,
  materials, submissions, and results. It accepts a short-lived encrypted
  `access_token`, or refreshes automatically with public `config.client_id` plus
  encrypted `refresh_token` and `client_secret`. Set `config.timezone` so Google
  due-date/date-time objects become the correct UTC instant.
- the iPhone Calendar collector emits ordinary calendar evidence; the School
  reconciler only creates a class occurrence from an unambiguous exact course
  match and sends ambiguous matches to Inbox.

Both LMS adapters paginate with durable checkpoints, retain immutable source
revisions, surface 401/429 failures, and leave consequential reconciliation to
the first-party School module.
