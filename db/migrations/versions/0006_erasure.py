"""Erasure requests and the suppression list.

Revision ID: 0006
Revises: 0005

privacy.erasure_request tracks a right-to-erasure request (GDPR art. 17) by the HMAC of the identifier: the
plaintext identifier is never stored. privacy.suppression is the list the gate checks, so a webhook re-sent
for an erased person is deleted instead of analysed again. Only privacy_admin reads or writes either table:
the default privileges of migration 0001 would let transform_rw read them, and it has no need to.
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table privacy.erasure_request (
          request_id      uuid primary key,
          identifier_type text not null check (identifier_type in ('panelist_id')),
          identifier_hmac text not null,
          key_version     smallint not null references privacy.hmac_key_registry(key_version),
          mode            text not null default 'delete' check (mode in ('delete', 'anonymize')),
          requested_at    timestamptz not null default now(),
          due_at          timestamptz not null,
          status          text not null check (
            status in ('received', 'in_progress', 'completed', 'failed', 'no_match')),
          rows_affected   jsonb,
          completed_at    timestamptz,
          verified_at     timestamptz
        )
        """
    )
    op.execute(
        """
        create table privacy.suppression (
          identifier_hmac text primary key,
          key_version     smallint not null,
          request_id      uuid references privacy.erasure_request(request_id),
          added_at        timestamptz not null default now()
        )
        """
    )
    op.execute(
        "create index erasure_request_open_idx on privacy.erasure_request (status, requested_at)"
    )
    op.execute("revoke all on privacy.erasure_request, privacy.suppression from public")
    op.execute("revoke all on privacy.erasure_request, privacy.suppression from transform_rw")
    op.execute("grant select, insert, update on privacy.erasure_request to privacy_admin")
    op.execute("grant select, insert on privacy.suppression to privacy_admin")
    # the second verification compares the marts with the facts (aggregates: it reads them, never changes them)
    op.execute("grant usage on schema marts to privacy_admin")
    op.execute("grant select on all tables in schema marts to privacy_admin")
    op.execute(
        "alter default privileges for role transform_rw in schema marts "
        "grant select on tables to privacy_admin"
    )


def downgrade() -> None:
    op.execute(
        "alter default privileges for role transform_rw in schema marts "
        "revoke select on tables from privacy_admin"
    )
    op.execute("revoke select on all tables in schema marts from privacy_admin")
    op.execute("revoke usage on schema marts from privacy_admin")
    op.execute("drop table if exists privacy.suppression")
    op.execute("drop table if exists privacy.erasure_request")
