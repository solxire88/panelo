"""One row per data quality check per run, from dbt tests and Soda contracts.

Revision ID: 0009
Revises: 0008

The orchestration job writes it as transform_rw (the default privileges of migration 0001 already give that
role insert and update on every new meta table). It holds check names, object names and failure counts, never
row content. An alert rule (P5) reads it.
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table meta.quality_check_result (
          run_id      text not null,
          tool        text not null check (tool in ('dbt', 'soda')),
          check_name  text not null,
          object_name text not null,
          severity    text not null check (severity in ('error', 'warn')),
          status      text not null check (status in ('pass', 'fail', 'error', 'skipped')),
          failures    bigint,
          executed_at timestamptz not null,
          primary key (run_id, tool, check_name)
        )
        """
    )
    op.execute(
        "create index quality_check_result_failed_idx on meta.quality_check_result "
        "(executed_at) where status in ('fail', 'error')"
    )
    op.execute("revoke all on meta.quality_check_result from public")


def downgrade() -> None:
    op.execute("drop table if exists meta.quality_check_result")
