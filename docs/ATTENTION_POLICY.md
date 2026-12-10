# Minimal attention policy

**Status:** implemented and tested on SQLite and PostgreSQL/pgvector.

The policy decides whether a passive memory discovery may interrupt. It does
not govern explicit reminders or user-requested deadlines; those keep their
existing commitment and notification settings.

## Levels

| Level | Behavior |
| --- | --- |
| `off` | Passive discoveries remain searchable memory but create no proactive notification. Explicit reminders still fire. |
| `digest` | Noteworthy discoveries are collected into one quiet daily digest notification. Nothing is pushed immediately. |
| `interrupt_for_consequences` | Only a verified, consequential change can create a proactive notification. Uncertain, contradictory, merely interesting, or unverified findings stay quiet. |

The default is `interrupt_for_consequences`, which preserves the previous
conservative behavior. The policy is stored per owner in
`attention_policies` and exposed at:

- `GET /api/v1/attention/policy`
- `PUT /api/v1/attention/policy` with `{"level": "...", "digest_hour": 18}`

The Settings UI has an **Attention** tab. The policy is shared by all sources;
it has no School dependency.

## What counts as a discovery

Only already-grounded memory findings are considered:

- an applied correction to an existing commitment or context;
- an unresolved claim conflict.

Ordinary observations about interests, plans, or states do not call the
attention service at all. They become claims and search results without an
interruption.

A verified consequence means a direct-user correction that was actually
applied, with sufficient factual confidence. Reported third-party claims,
low-confidence corrections, and contradictions are not verified. Under the
default level they create no notification. If the user explicitly chooses
`digest`, those findings are collected in the daily digest instead.

## Privacy and deletion

Before creating any notification, the attention service checks the source:

- a conversation-derived claim is eligible only when its conversation is still
  `contribute` and the turn is not retracted;
- private memory policies suppress the source;
- superseded, rejected, or invalidated claims are ignored;
- deleted conversations remove their claims before attention runs;
- erasing a conversation or capture also removes its items from pending digests
  and cancels a pending consequence notice.

Private and retracted conversation data therefore cannot leak into proactive
suggestions.

## Reminders and notifications

Attention notifications are separate rows from explicit reminders:

- `attention_consequence` for a verified, consequential change;
- `memory_digest` for the daily digest.

Explicit `commitment_due`, `school_*`, class, and user-requested reminders are
not cancelled or rescheduled by changing the attention level. The policy only
controls the passive-discovery channel.

## Verification

Attention tests cover:

1. an ordinary interest becomes claims/search memory with no notification;
2. an uncertain contradiction creates an Inbox review but no notification;
3. a verified direct correction to a commitment creates one
   `attention_consequence` notification;
4. `off` keeps an explicit due reminder pending and suppresses a verified
   discovery notification;
5. `digest` collects multiple findings into one pending daily digest;
6. private and retracted conversation claims never surface;
7. policy HTTP is owner-scoped and independent of School.

Full-suite results: SQLite **382 passed, 5 skipped**; PostgreSQL/pgvector **384 passed, 3 skipped**. Full details are recorded in [report.md](../report.md).
