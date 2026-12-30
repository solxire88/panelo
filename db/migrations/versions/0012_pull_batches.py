"""Pull connectors: a batch per page, per survey; the old Formbricks-only staging table goes.

Revision ID: 0012
Revises: 0011

- raw.ingest_batch.source_survey_id: the pull cursor is per survey (cursor_to of the newest batch).
- ingest_rw may read ingest_batch.batch_id, and nothing else, so that it can set the counts of the batch it
  just inserted (an UPDATE with a WHERE clause needs SELECT on the column it filters on).
- staging.stg_formbricks__events is replaced by staging.stg_events, one model for every source. The old table
  is dropped: erasure and the gate would no longer reach the rows left in it.
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table raw.ingest_batch add column source_survey_id text")
    op.execute("grant select (batch_id) on raw.ingest_batch to ingest_rw")
    op.execute("drop table if exists staging.stg_formbricks__events cascade")


def downgrade() -> None:
    op.execute("revoke select (batch_id) on raw.ingest_batch from ingest_rw")
    op.execute("alter table raw.ingest_batch drop column if exists source_survey_id")
