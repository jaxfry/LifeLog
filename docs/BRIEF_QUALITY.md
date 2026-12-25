# Brief quality + lemons guard (2026-12-24 night run, B4)

The wake brief is what Solace speaks. Thesis: stop remembering without
worrying — and stop being reminded of things you already dismissed
(the "lemons" problem: stale facts sneaking back unprompted).

## Shapes

- **Default (B14)**: `moment=wake`/`morning` with no `mode` returns
  **compact** capped at 900 chars (~200 tok; overflow counted out loud) on
  both REST and MCP — the wave-2 sim persona asked wake with no mode and
  got a ~919-tok full brief every morning. Explicit `mode=full` always wins, and an explicit
  `max_chars` with no mode also keeps full at that size; non-wake moments default to full.
  Compact trimming never shortens a title below ~16 chars; below
  that, lines yield to counted overflow (tomorrow first) instead.
- **Full** (`GET /api/v1/clients/brief?mode=full`, MCP `mode:"full"`):
  headline, highlights, declared context, `open_commitments` (confident
  only, each with `source_ref` + `salience`), `needs_review` (flagged
  obligations with `reason`), answered questions, active threads, recent
  captures, `pending_inbox_count`, `unreadable_captures`, pull-tools.
- **Compact** (`?mode=compact` / MCP `mode:"compact"`): speakable wake
  shape — `missed_reminders`/`missed_count` first when a reminder never
  synced to the phone (B5), `open_commitments:[{title,due,ref}]` (same key as full mode), plus
  `needs_review`/`needs_review_count`,
  `unreadable_captures`, `pending_inbox_count` only when nonzero.
  Typical morning (4 commitments): ~526 chars / ~131 tokens.
  `scripts/solace_wake.py` requests compact and renders due lines,
  review count, and unreadable-photo count.

## Trimming order (obligations last)

`max_chars` is a hard cap including the budget block (it used to be
exceeded). Trimming drops, in order: pull-tools → recent captures →
active threads → answered questions → declared-context prose →
highlights → activity → capabilities → commitment entry metadata →
far/unprotected commitments → needs-review detail. Overdue/today/tomorrow
commitments are **protected**: if the full skeleton cannot fit them, the
brief falls back to the compact shape instead of dropping them. At any
budget ≥ ~400 chars, today/tomorrow obligations are present with full
titles and source refs. If full-mode trimming would drop obligations
that compact keeps inside the same budget, compact wins.

Measured (4 commitments due +0..+3d, 4 recent captures):

| budget | before | after |
|---|---|---|
| 6000 | 2616 chars, 4 due | 3041 chars full (citations/honesty fields), 4 due |
| 2000 | 2006 chars (over), 4 due | 1611 chars, 4 due |
| 1000 | 1025 chars (over), 2 due | 526 chars compact, 4 due |
| 500 | 653 chars (over), **0 due** | 421 chars compact, 3 due |
| 400 | 653 chars (over), **0 due** | 318 chars compact, 2 protected due |

## Lemons guard

1. **Rejected/dismissed obligations never resurface.** Root cause: Inbox
   reject flipped only the `ReviewItem`; the underlying claim kept
   surfacing as an "active thread". Now the decision is marked on the
   claim (`data.obligation_decision`), and the brief compiler excludes
   every claim with a `source_obligation` review item from threads
   (obligations are represented by their commitment, or by nothing when
   rejected) — which also covers rejections made before this fix. The
   fact stays searchable memory ("keep as memory" still means that).
2. **Suppressed topics** ("stop mentioning X"), ported from the
   agent-first experiment's `SuppressedFact`: `POST/GET/DELETE
   /api/v1/brief/suppressions` (owner JWT, visible, revocable,
   idempotent create). Case/punctuation-insensitive substring matching
   filters brief commitments/threads/captures/context/answers and agent
   recall (`search_memories`, `list_deadlines`, hence MCP
   `lifelog_search`/`lifelog_commitments`) — a muted topic must not
   resurface through a deadline list either. Owner user-context pulls
   are not filtered.
   Migration `041_suppressed_topics`.
3. **Salience decay** (`app/services/brief_quality.py`, deterministic,
   injected `now`): threads decay with a 7-day half-life (change /
   open-question / prior-observation relevance extends life, floor
   0.08); recent captures decay with a 5-day half-life (intent extends,
   floor 0.06) instead of the flat 14-day cutoff; commitments gain
   salience as deadlines approach (overdue ≥ today > tomorrow > week >
   far > dateless) and are salience-sorted.

## Honesty

Ambiguous/conflict/past/unresolved-date obligations (and source-changed
`requires_review` ones) appear under `needs_review` with a reason —
never as headline/highlight facts. Highlights say "N obligations need
review — date unclear" and "1 photo couldn't be read"
(`unreadable_captures` = pending `capture_processing_failure` items in
scope) instead of silent limbo or a false "all clear".

## Known leftovers

- Thread candidates still come from `list_threads(highlights=True)`
  (recent-biased, ≤4); decay filters/sorts that set, it cannot resurrect
  an old-but-relevant thread the candidate query never returned.
- Recent-capture snippets are whole-capture text; a board photo mixing
  accepted and rejected lines can still show the rejected line inside a
  snippet in full mode (compact mode has no snippets). Suppression
  patterns do filter snippets.
- Commitment reads in the brief enforce visibility in bulk
  (`visible_targets`, same semantics as per-item `target_visible`);
  whole-life grants do not see selected-areas/private commitments.

## Completeness contract (B8, wave 3)

The lived sim found the brief big yet incomplete: `pending_inbox_count`
was 0 with items pending, and due-today lines were present only 22/41.
Wave 2 added the counts; B8 made them exact and the due list complete:

- **Counts are exact and scoped.** `pending_inbox_count` /
  `unreadable_captures` count every pending item in scope (no fetch cap).
  An item's anchor (its capture, else its source record) decides scope
  under the same visibility rules as commitments: a School grant counts
  School-capture items even without a `life_area_id` tag, and never
  counts Personal/private ones — not even as a number. Tag-only items
  count for their tagged area unless the source record is restricted.
  Whole-life counts everything except private/excluded/selected-areas
  anchors. Suppressed topics are muted from the count. Compact mode
  always carries `pending_inbox_count` (0 = checked and clear) and
  trimming never drops it.
- **Due lines are never silently dropped.** Every open commitment is
  considered (no arbitrary fetch cap); overdue/today/tomorrow sort first
  in calendar order and the shown list grows past 8 (to 16) to hold
  them. Anything beyond that — or trimmed by a small budget — is counted
  in `overflow` per bucket with a spoken `overflow_line`
  ("+3 more due today"). Full briefs carry `counts`
  (open/needs-review/overdue/today/tomorrow/dateless) and
  `needs_review_count` as totals, not capped-list lengths.
- **Today/tomorrow are owner-local** (planning-profile timezone, then
  latest capture timezone, then UTC) — UTC date is already tomorrow on
  a Vancouver evening.
- **Deadline recall is exact.** `list_deadlines` accepts an inclusive
  owner-local date window (`due_date_from`/`due_date_until` + `timezone`)
  alongside the instant window, returns all matches sorted with
  `total_matching`/`truncated`, flags uncertain dates
  (`date_needs_review`, original phrase, source ref), and counts
  dateless open obligations in `dateless_count` instead of omitting
  them silently. With no LLM available, a plainly deadline-shaped
  question gets a labelled deterministic lookup answer instead of an
  error.
- **Latency.** Visibility is bulk (`visible_targets`/`blocked_targets`
  in `app/services/context.py`: level-by-level upstream closure, same
  semantics as per-item `target_visible`). Seeded 500 captures / 100
  commitments / 60 pending: ~100 ms warm and 29 SQL queries per brief
  compile (SQLite, contended VM), versus 2+ queries per commitment and
  capture before.
