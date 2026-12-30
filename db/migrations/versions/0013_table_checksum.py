"""Replay checksums (brief 3.7, SC4): one row per dbt-owned table and build.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table meta.table_checksum (
          build_id    uuid not null,
          schema_name text not null,
          table_name  text not null,
          row_count   bigint not null,
          checksum    text not null,
          computed_at timestamptz not null default now(),
          primary key (build_id, schema_name, table_name)
        )
        """
    )
    op.execute("grant select, insert on meta.table_checksum to transform_rw")


def downgrade() -> None:
    op.execute("drop table meta.table_checksum")
