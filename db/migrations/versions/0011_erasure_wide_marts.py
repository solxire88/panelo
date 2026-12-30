"""Let erasure delete from the marts.

Revision ID: 0011
Revises: 0010

The wide marts (marts.mart_survey__<survey_key>) hold one row per response, so right to erasure must
delete from them. privacy_admin could only read the marts (migration 0006).
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("grant delete on all tables in schema marts to privacy_admin")
    op.execute(
        "alter default privileges for role transform_rw in schema marts "
        "grant delete on tables to privacy_admin"
    )


def downgrade() -> None:
    op.execute(
        "alter default privileges for role transform_rw in schema marts "
        "revoke delete on tables from privacy_admin"
    )
    op.execute("revoke delete on all tables in schema marts from privacy_admin")
