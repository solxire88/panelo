"""Baseline: roles, schemas, raw and meta tables, grants.

Revision ID: 0001
Revises:

Creates the roles (passwords read from secret files, never from git), the seven schemas of ADR 0002,
the four baseline tables of brief section 3, and applies db/roles.sql.

Not here yet: raw.response_event.screen_state and its index (added with the age and consent gate
in P2, in its own migration) and the other raw, privacy, meta and audit tables (each is added by
the phase that uses it).

Roles are cluster-wide, so downgrade drops the schemas but leaves the roles in place.
"""

import os
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

ROLES = ("ingest_rw", "transform_rw", "bi_ro")
# Filled by dbt: owned by transform_rw, so a full refresh can recreate its own tables.
DBT_SCHEMAS = ("staging", "intermediate", "quarantine", "core", "marts")
ALEMBIC_SCHEMAS = ("raw", "privacy", "meta", "audit")

ROLES_SQL = Path(__file__).resolve().parents[2] / "roles.sql"


def _password(role: str) -> str:
    """Read a role password from its secret file ($<ROLE>_PASSWORD_FILE overrides the path)."""
    path = os.environ.get(f"{role.upper()}_PASSWORD_FILE", f"/run/secrets/{role}_password")
    return Path(path).read_text(encoding="utf-8").strip()


def _create_roles() -> None:
    bind = op.get_bind()
    for role in ROLES:
        exists = bind.execute(
            text("select 1 from pg_roles where rolname = :r"), {"r": role}
        ).scalar()
        if exists:
            # Never change an existing role's password: roles are shared by the whole cluster.
            continue
        # psycopg2 fills :pw client-side, which CREATE ROLE needs (no server-side parameter).
        # The role name is a constant from ROLES above, never user input.
        bind.execute(
            text(f"create role {role} login password :pw"),
            {"pw": _password(role)},
        )


def _grant_connect() -> None:
    bind = op.get_bind()
    db = bind.execute(text("select quote_ident(current_database())")).scalar()
    for role in ROLES:
        bind.exec_driver_sql(f"grant connect on database {db} to {role}")


def upgrade() -> None:
    _create_roles()
    _grant_connect()

    for schema in ALEMBIC_SCHEMAS:
        op.execute(f"create schema {schema}")
    for schema in DBT_SCHEMAS:
        op.execute(f"create schema {schema} authorization transform_rw")

    op.execute(
        """
        create table raw.ingest_batch (
          batch_id        uuid primary key,
          source_system   text not null,
          source_instance text not null,
          channel         text not null check (channel in ('pull','upload','replay')),
          started_at      timestamptz not null default now(),
          finished_at     timestamptz,
          cursor_from     text,
          cursor_to       text,
          rows_received   int,
          rows_inserted   int,
          status          text not null check (status in ('running','succeeded','failed')),
          error           text
        )
        """
    )
    op.execute(
        """
        create table raw.response_event (
          event_id           bigint generated always as identity primary key,
          source_system      text not null
            check (source_system in ('formbricks','limesurvey','google_forms','file')),
          source_instance    text not null,
          ingest_channel     text not null
            check (ingest_channel in ('webhook','pull','upload','replay')),
          source_survey_id   text not null,
          source_response_id text,
          source_event_id    text,
          event_type         text not null,
          dedupe_key         text not null unique,
          received_at        timestamptz not null default now(),
          source_event_at    timestamptz,
          payload            jsonb not null,
          payload_sha256     bytea not null,
          http_headers       jsonb not null default '{}',
          signature_status   text not null check (signature_status in ('valid','not_applicable')),
          batch_id           uuid references raw.ingest_batch(batch_id),
          pii_state          text not null default 'plaintext'
            check (pii_state in ('plaintext','tokenized')),
          pii_tokenized_at   timestamptz
        )
        """
    )
    op.execute(
        "create index response_event_received_brin on raw.response_event using brin (received_at)"
    )
    op.execute(
        "create index response_event_response_idx "
        "on raw.response_event (source_system, source_survey_id, source_response_id)"
    )

    op.execute(
        """
        create table meta.pipeline_run (
          run_id             text primary key,
          job_name           text not null,
          trigger            text not null,
          status             text not null,
          started_at         timestamptz not null,
          finished_at        timestamptz,
          events_in          int,
          responses_upserted int,
          rows_quarantined   int,
          max_received_at    timestamptz,
          error_class        text,
          error_message      text,
          git_sha            text
        )
        """
    )
    op.execute(
        """
        create table meta.ingest_rejection (
          rejected_at timestamptz not null default now(),
          path        text,
          reason      text,
          body_sha256 bytea,
          body_bytes  int
        )
        """
    )

    # Plain SQL with no placeholders: run it through the DBAPI cursor so percent signs stay literal.
    op.get_bind().exec_driver_sql(ROLES_SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    for schema in (*DBT_SCHEMAS, *ALEMBIC_SCHEMAS):
        op.execute(f"drop schema if exists {schema} cascade")
