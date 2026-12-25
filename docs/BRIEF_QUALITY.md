# Brief quality + lemons guard (2026-12-24 night run, B4)

The wake brief is what Solace speaks. Thesis: stop remembering without
worrying — and stop being reminded of things you already dismissed
(the "lemons" problem: stale facts sneaking back unprompted).

## Shapes

- **Full** (`GET /api/v1/clients/brief`, MCP `lifelog_context_brief`):
  headline, highlights, declared context, `open_commitments` (confident
  only, each with `source_ref` + `salience`), `needs_review` (flagged
  obligations with `reason`), answered questions, active threads, recent
  captures, `pending_inbox_count`, `unreadable_captures`, pull-tools.
- **Compact** (`?mode=compact` / MCP `mode:"compact"`): speakable wake
  shape — `missed_reminders`/`missed_count` first when a reminder never
  synced to the phone (B5), `due:[{title,due,ref}]`, plus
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
   recall (`search_memories`, hence MCP `lifelog_search`). Explicit
   pulls (`lifelog_commitments`, user-context) are not filtered — the
   guard binds unprompted surfacing, not the owner's own queries.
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
- Suppressions are not yet in the account export (export lane owns that
  surface); they are listed via the API.
- Recent-capture snippets are whole-capture text; a board photo mixing
  accepted and rejected lines can still show the rejected line inside a
  snippet in full mode (compact mode has no snippets). Suppression
  patterns do filter snippets.
- Commitment reads in the brief now enforce `target_visible` per item
  (previously `list_deadlines` area-scope only) — a privacy strengthening;
  whole-life grants no longer see selected-areas/private commitments.
