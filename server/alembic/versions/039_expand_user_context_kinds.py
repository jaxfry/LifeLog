"""expand user_context kinds for About Me background and instructions

Revision ID: 039
Revises: 038
"""

from alembic import op

revision = "039"
down_revision = "038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_user_context_kind", "user_context", type_="check")
    op.create_check_constraint(
        "ck_user_context_kind",
        "user_context",
        "kind IN ('background','goal','instruction','preference','decision')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_user_context_kind", "user_context", type_="check")
    # Safely preserve any background/instruction declarations as preference entries so downgrade never fails.
    op.execute(
        "UPDATE user_context "
        "SET key = LEFT(kind || '_' || SUBSTR(CAST(id AS TEXT), 1, 8) || '_' || key, 100), "
        "    kind = 'preference' "
        "WHERE kind IN ('background', 'instruction')"
    )
    op.create_check_constraint(
        "ck_user_context_kind",
        "user_context",
        "kind IN ('goal','preference','decision')",
    )
