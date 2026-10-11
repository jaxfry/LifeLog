"""allow distinct current entities to share a normalized name

Revision ID: 025
Revises: 024
"""

import sqlalchemy as sa
from alembic import op

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Names are retrieval candidates; only external identities are unique."""
    op.drop_index("uq_entities_owner_current_name", table_name="entities")
    op.create_index(
        "ix_entities_owner_current_name",
        "entities",
        ["owner_user_id", "entity_type", "canonical_key"],
        unique=False,
        postgresql_where=sa.text("is_superseded = false AND canonical_key IS NOT NULL"),
    )


def downgrade() -> None:
    # Refuse to silently merge or discard distinct people/courses merely to make
    # an older uniqueness assumption fit again.
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM entities
                    WHERE is_superseded = false
                      AND owner_user_id IS NOT NULL
                      AND canonical_key IS NOT NULL
                    GROUP BY owner_user_id, entity_type, canonical_key
                    HAVING count(*) > 1
                ) THEN
                    RAISE EXCEPTION
                        'cannot downgrade 025 while distinct current entities share a canonical name';
                END IF;
            END
            $$
            """
        )
    )
    op.drop_index("ix_entities_owner_current_name", table_name="entities")
    op.create_index(
        "uq_entities_owner_current_name",
        "entities",
        ["owner_user_id", "entity_type", "canonical_key"],
        unique=True,
        postgresql_where=sa.text(
            "is_superseded = false AND owner_user_id IS NOT NULL AND canonical_key IS NOT NULL"
        ),
    )
