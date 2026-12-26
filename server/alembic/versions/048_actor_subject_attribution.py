"""actor/subject attribution on captures and events

Revision ID: 048
Revises: 047 (renumbered in megaloop integration 1; was 045 on impl-e)
Create Date: 2026-12-25 23:59:00.000000

Any-life P0-1 groundwork (subject != owner): who produced a capture /
event and who it is about, distinct from the account owner.

- ``captures.actor_kind`` defaults to ``owner`` and ``subject_kind`` to
  ``self``: existing rows were owner-device captures under the old
  single-subject assumption, and backfilling anything else would invent
  doubt about the whole archive. New shared-device captures can say
  ``other``/``unknown`` explicitly.
- ``events.actor_kind``/``subject_kind`` default to ``unknown``: source
  events (shared scale, watch, speaker) are not evidence the owner was
  the actor. Unknown-actor rows are quarantined from inference/briefs.
- ``attribution_source`` records how attribution was decided
  (``default`` / ``explicit`` / ``inferred``) so a correction can stick
  and be audited.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "048"
down_revision: str | Sequence[str] | None = "047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("actor_kind", sa.String(), False),
    ("actor_label", sa.String(), True),
    ("subject_kind", sa.String(), False),
    ("subject_label", sa.String(), True),
    ("attribution_confidence", sa.Float(), True),
    ("attribution_source", sa.String(), False),
)


def _add(table: str, actor_default: str, subject_default: str) -> None:
    defaults = {
        "actor_kind": actor_default,
        "subject_kind": subject_default,
        "attribution_source": "default",
    }
    for name, type_, nullable in _COLUMNS:
        kwargs: dict = {"nullable": nullable}
        if name in defaults:
            kwargs["server_default"] = defaults[name]
        op.add_column(table, sa.Column(name, type_, **kwargs))
    # SQLite cannot ALTER in check constraints; fresh SQLite schemas get
    # them from model metadata, Postgres (production) gets them here.
    if op.get_bind().dialect.name != "sqlite":
        op.create_check_constraint(
            f"ck_{table}_actor_kind", table,
            "actor_kind IN ('owner','other','unknown')",
        )
        op.create_check_constraint(
            f"ck_{table}_subject_kind", table,
            "subject_kind IN ('self','other','unknown')",
        )
        op.create_check_constraint(
            f"ck_{table}_attribution_confidence", table,
            "attribution_confidence IS NULL OR "
            "(attribution_confidence >= 0 AND attribution_confidence <= 1)",
        )
    op.create_index(f"ix_{table}_actor_kind", table, ["actor_kind"])
    op.create_index(f"ix_{table}_subject_kind", table, ["subject_kind"])


def _drop(table: str) -> None:
    op.drop_index(f"ix_{table}_subject_kind", table_name=table)
    op.drop_index(f"ix_{table}_actor_kind", table_name=table)
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint(f"ck_{table}_attribution_confidence", table, type_="check")
        op.drop_constraint(f"ck_{table}_subject_kind", table, type_="check")
        op.drop_constraint(f"ck_{table}_actor_kind", table, type_="check")
    for name, _type, _nullable in reversed(_COLUMNS):
        op.drop_column(table, name)


def upgrade() -> None:
    _add("captures", "owner", "self")
    _add("events", "unknown", "unknown")


def downgrade() -> None:
    _drop("events")
    _drop("captures")
