"""Pseudonymization tables: the HMAC key registry and the respondent key of every screened event.

Revision ID: 0005
Revises: 0004

privacy.hmac_key_registry records which key versions exist and a short fingerprint of each (never the key),
so the gate can refuse to run with a key that is not the one the existing respondent keys were made with.
privacy.event_respondent holds, per screened raw event, the HMAC-SHA256 of the normalized identity value.
It references the raw event with ON DELETE CASCADE: deleting an event (the gate, retention, erasure) removes
its respondent key with it, so no pseudonym outlives its event.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table privacy.hmac_key_registry (
          key_version smallint primary key,
          fingerprint text not null,
          created_at  timestamptz not null default now(),
          retired_at  timestamptz
        )
        """
    )
    op.execute(
        """
        create table privacy.event_respondent (
          event_id       bigint primary key references raw.response_event(event_id) on delete cascade,
          respondent_key text not null,
          identity_basis text not null check (identity_basis in ('panelist_id', 'anonymous')),
          key_version    smallint not null references privacy.hmac_key_registry(key_version),
          created_at     timestamptz not null default now()
        )
        """
    )
    op.execute("create index event_respondent_key_idx on privacy.event_respondent (respondent_key)")
    # only privacy_admin writes them (the migration-0001 defaults give transform_rw and privacy_admin read)
    op.execute("revoke all on privacy.hmac_key_registry, privacy.event_respondent from public")
    op.execute(
        "grant insert on privacy.hmac_key_registry, privacy.event_respondent to privacy_admin"
    )
    op.execute(
        "grant select on privacy.hmac_key_registry, privacy.event_respondent to transform_rw"
    )


def downgrade() -> None:
    op.execute("drop table if exists privacy.event_respondent")
    op.execute("drop table if exists privacy.hmac_key_registry")
