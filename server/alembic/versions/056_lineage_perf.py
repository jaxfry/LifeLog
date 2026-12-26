"""lineage perf: restriction-seed indexes + epoch triggers (megaloop impl-x;
renumbered 055->056 at integration-5, U's ask-ledger snapshot owns 055)

Bulk lineage verdicts enumerate blocking seeds (private/excluded/selected
policies, unprocessable or missing captures, superseded events) and walk
descendants, instead of walking every target's upstream closure. The seed
set is cached per owner keyed by lineage_epochs.epoch; triggers bump the
epoch on exactly the mutations that can change a seed set, so the cache is
never stale. Ordinary drain writes (new readings/edges to owned captures,
capture status progressions not involving cancellation, non-superseded
events) do not bump.

Revision ID: 056
Revises: 055
Create Date: 2026-12-26 00:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "056"
down_revision: str | Sequence[str] | None = "055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTIONS = ["""
CREATE OR REPLACE FUNCTION lifelog_bump_lineage_epoch(owner uuid) RETURNS void AS $$
BEGIN
    IF owner IS NULL THEN RETURN; END IF;
    INSERT INTO lineage_epochs (owner_user_id, epoch, updated_at)
    VALUES (owner, 1, now() AT TIME ZONE 'utc')
    ON CONFLICT (owner_user_id) DO UPDATE
        SET epoch = lineage_epochs.epoch + 1,
            updated_at = now() AT TIME ZONE 'utc';
END;
$$ LANGUAGE plpgsql""",
"""
CREATE OR REPLACE FUNCTION lifelog_capture_unprocessable(c captures) RETURNS boolean AS $$
BEGIN
    RETURN c.status = 'cancelled'
        OR (CASE jsonb_typeof(c.privacy -> 'excluded')
            WHEN 'boolean' THEN (c.privacy ->> 'excluded')::boolean
            WHEN 'number' THEN (c.privacy ->> 'excluded')::numeric <> 0
            WHEN 'string' THEN c.privacy ->> 'excluded' <> ''
            WHEN 'array' THEN jsonb_array_length(c.privacy -> 'excluded') > 0
            WHEN 'object' THEN c.privacy -> 'excluded' <> '{}'::jsonb
            ELSE false END)
        OR c.privacy ->> 'process' = 'false'
        OR c.privacy ->> 'visibility' = 'private';
END;
$$ LANGUAGE plpgsql""",
"""
CREATE OR REPLACE FUNCTION lifelog_lineage_policy_trigger() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM lifelog_bump_lineage_epoch(OLD.user_id);
        RETURN OLD;
    END IF;
    PERFORM lifelog_bump_lineage_epoch(NEW.user_id);
    IF TG_OP = 'UPDATE' AND OLD.user_id <> NEW.user_id THEN
        PERFORM lifelog_bump_lineage_epoch(OLD.user_id);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql""",
"""
CREATE OR REPLACE FUNCTION lifelog_lineage_capture_trigger() RETURNS trigger AS $$
DECLARE edge_owner uuid;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF lifelog_capture_unprocessable(NEW) OR EXISTS (
            SELECT 1 FROM memory_dependencies
            WHERE owner_user_id = NEW.user_id AND source_type = 'capture'
              AND source_id = NEW.id
        ) THEN
            PERFORM lifelog_bump_lineage_epoch(NEW.user_id);
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        PERFORM lifelog_bump_lineage_epoch(OLD.user_id);
        FOR edge_owner IN
            SELECT DISTINCT owner_user_id FROM memory_dependencies
            WHERE source_type = 'capture' AND source_id = OLD.id
        LOOP
            PERFORM lifelog_bump_lineage_epoch(edge_owner);
        END LOOP;
        RETURN OLD;
    END IF;
    -- UPDATE: only cancellation, privacy, or ownership changes move seeds.
    IF (OLD.status = 'cancelled') <> (NEW.status = 'cancelled')
       OR OLD.privacy IS DISTINCT FROM NEW.privacy
       OR OLD.user_id IS DISTINCT FROM NEW.user_id THEN
        PERFORM lifelog_bump_lineage_epoch(OLD.user_id);
        PERFORM lifelog_bump_lineage_epoch(NEW.user_id);
        IF OLD.user_id IS DISTINCT FROM NEW.user_id THEN
            FOR edge_owner IN
                SELECT DISTINCT owner_user_id FROM memory_dependencies
                WHERE source_type = 'capture' AND source_id = NEW.id
            LOOP
                PERFORM lifelog_bump_lineage_epoch(edge_owner);
            END LOOP;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql""",
"""
CREATE OR REPLACE FUNCTION lifelog_lineage_event_trigger() RETURNS trigger AS $$
DECLARE edge_owner uuid; event_id uuid;
BEGIN
    IF TG_OP = 'INSERT' AND NOT NEW.is_superseded THEN RETURN NEW; END IF;
    IF TG_OP = 'DELETE' AND NOT OLD.is_superseded THEN RETURN OLD; END IF;
    IF TG_OP = 'UPDATE' AND NOT OLD.is_superseded AND NOT NEW.is_superseded THEN
        RETURN NEW;
    END IF;
    event_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END;
    FOR edge_owner IN
        SELECT DISTINCT owner_user_id FROM memory_dependencies
        WHERE source_type = 'event' AND source_id = event_id
    LOOP
        PERFORM lifelog_bump_lineage_epoch(edge_owner);
    END LOOP;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$ LANGUAGE plpgsql""",
"""
CREATE OR REPLACE FUNCTION lifelog_lineage_dependency_trigger() RETURNS trigger AS $$
DECLARE row_owner uuid; row_type text; row_id uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN
        row_owner := OLD.owner_user_id; row_type := OLD.source_type; row_id := OLD.source_id;
    ELSE
        row_owner := NEW.owner_user_id; row_type := NEW.source_type; row_id := NEW.source_id;
    END IF;
    IF row_type = 'capture' AND NOT EXISTS (
        SELECT 1 FROM captures WHERE id = row_id AND user_id = row_owner
    ) THEN
        PERFORM lifelog_bump_lineage_epoch(row_owner);
    ELSIF row_type = 'event' AND EXISTS (
        SELECT 1 FROM events WHERE id = row_id AND is_superseded
    ) THEN
        PERFORM lifelog_bump_lineage_epoch(row_owner);
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$ LANGUAGE plpgsql""",
]

_TRIGGERS = [
    ("trg_lineage_policies", "memory_policies", "lifelog_lineage_policy_trigger"),
    ("trg_lineage_captures", "captures", "lifelog_lineage_capture_trigger"),
    ("trg_lineage_events", "events", "lifelog_lineage_event_trigger"),
    ("trg_lineage_dependencies", "memory_dependencies",
     "lifelog_lineage_dependency_trigger"),
]

# Full signatures: DROP FUNCTION name() silently no-ops (IF EXISTS) when the
# function takes arguments, leaving lifelog_capture_unprocessable(captures)
# behind to block 006's DROP TABLE captures on PG (AW PG re-proof, c11).
_FUNCTION_NAMES = [
    "lifelog_lineage_dependency_trigger()",
    "lifelog_lineage_event_trigger()",
    "lifelog_lineage_capture_trigger()",
    "lifelog_lineage_policy_trigger()",
    "lifelog_capture_unprocessable(captures)",
    "lifelog_bump_lineage_epoch(uuid)",
]


def upgrade() -> None:
    op.create_table(
        "lineage_epochs",
        sa.Column("owner_user_id", sa.UUID(), sa.ForeignKey("users.id"),
                  primary_key=True, nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_memory_policies_user_visibility", "memory_policies",
                    ["user_id", "visibility"])
    op.create_index("ix_memory_policies_user_sensitivity", "memory_policies",
                    ["user_id", "sensitivity"])
    op.create_index("ix_captures_user_status", "captures", ["user_id", "status"])
    if op.get_bind().dialect.name == "postgresql":
        for statement in _FUNCTIONS:
            op.execute(statement)
        for name, table, function in _TRIGGERS:
            op.execute(
                f"CREATE TRIGGER {name} AFTER INSERT OR UPDATE OR DELETE "
                f"ON {table} FOR EACH ROW EXECUTE FUNCTION {function}()"
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for name, table, _function in _TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
        for function in _FUNCTION_NAMES:
            op.execute(f"DROP FUNCTION IF EXISTS {function} CASCADE")
    op.drop_index("ix_captures_user_status", table_name="captures")
    op.drop_index("ix_memory_policies_user_sensitivity",
                  table_name="memory_policies")
    op.drop_index("ix_memory_policies_user_visibility",
                  table_name="memory_policies")
    op.drop_table("lineage_epochs")
