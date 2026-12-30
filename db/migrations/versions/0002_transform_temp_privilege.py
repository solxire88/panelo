"""Let transform_rw create temporary tables.

Revision ID: 0002
Revises: 0001

The warehouse database revokes every default privilege from PUBLIC (including TEMPORARY), so dbt's
incremental models (delete+insert stage their rows in a temporary table) failed on their second run.
Only transform_rw gets the privilege; the other application roles still cannot create anything.
"""

from alembic import op
from sqlalchemy import text

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _database() -> str:
    name = op.get_bind().execute(text("select quote_ident(current_database())")).scalar()
    return str(name)


def upgrade() -> None:
    op.get_bind().exec_driver_sql(f"grant temporary on database {_database()} to transform_rw")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(f"revoke temporary on database {_database()} from transform_rw")
