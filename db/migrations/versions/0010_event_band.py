"""Banded values of personal fields.

Revision ID: 0010
Revises: 0009

privacy.event_band holds, per screened event, the coarse band of each `pii.fields` entry with action band
(a postcode becomes its region, an age its ten-year band). Only the gate writes it. dbt reads it, so the
analysis layers see the band and never the precise value, which staging removes. Rows disappear with their
raw event (cascade), so a purge or an erasure takes them along.
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table privacy.event_band (
          event_id  bigint not null references raw.response_event(event_id) on delete cascade,
          canonical text not null,
          band_kind text not null check (band_kind in ('age_10y', 'region_fr_be')),
          band      text not null,
          primary key (event_id, canonical)
        )
        """
    )
    op.execute("revoke all on privacy.event_band from public")
    op.execute("grant insert on privacy.event_band to privacy_admin")
    op.execute("grant select on privacy.event_band to transform_rw")


def downgrade() -> None:
    op.execute("drop table if exists privacy.event_band")
