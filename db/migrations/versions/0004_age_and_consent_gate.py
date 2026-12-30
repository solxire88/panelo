"""The age and consent gate: screening columns, purge counts, audit log and the privacy_admin role.

Revision ID: 0004
Revises: 0003

What this adds (brief section 3.8, ADR 0002):

- raw.response_event.screen_state ('pending' | 'passed' | 'not_regulated') and screened_at. New events
  are 'pending'; only the gate changes that. dbt reads screened events only.
- meta.purged_response_count: the only trace of a response the gate deleted (a daily count by reason).
- audit.privacy_action: append-only log of privacy actions; a trigger refuses UPDATE, DELETE, TRUNCATE.
- meta.pipeline_run.max_screened_at: what the run covered, now that coverage follows screening.
- the privacy_admin role: the only role that may delete raw events or set screen_state. Its password is
  read from a secret file, like the other roles.
- ingest_rw may now INSERT only the columns the receiver sets. Without this a compromised receiver could
  insert a row already marked 'passed' and skip the gate.
"""

import os
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# every column the receiver (and later the pull connectors) sets; not screen_state or screened_at
INGEST_COLUMNS = (
    "source_system, source_instance, ingest_channel, source_survey_id, source_response_id, "
    "source_event_id, event_type, dedupe_key, received_at, source_event_at, payload, payload_sha256, "
    "http_headers, signature_status, batch_id, pii_state, pii_tokenized_at"
)
DBT_SCHEMAS = "staging, intermediate, core"


def _password(role: str) -> str:
    path = os.environ.get(f"{role.upper()}_PASSWORD_FILE", f"/run/secrets/{role}_password")
    return Path(path).read_text(encoding="utf-8").strip()


def _create_role() -> None:
    bind = op.get_bind()
    exists = bind.execute(text("select 1 from pg_roles where rolname = 'privacy_admin'")).scalar()
    if not exists:  # roles are cluster-wide: never change an existing role's password
        bind.execute(
            text("create role privacy_admin login password :pw"), {"pw": _password("privacy_admin")}
        )
    db = bind.execute(text("select quote_ident(current_database())")).scalar()
    bind.exec_driver_sql(f"grant connect on database {db} to privacy_admin")


def upgrade() -> None:
    _create_role()

    op.execute(
        """
        alter table raw.response_event
          add column screen_state text not null default 'pending'
            check (screen_state in ('pending', 'passed', 'not_regulated')),
          add column screened_at timestamptz,
          add constraint screened_has_a_time check (screen_state = 'pending' or screened_at is not null)
        """
    )
    op.execute(
        "create index response_event_pending_idx on raw.response_event (received_at) "
        "where screen_state = 'pending'"
    )
    op.execute(
        "create index response_event_screened_idx on raw.response_event (screened_at) "
        "where screened_at is not null"
    )
    op.execute("alter table meta.pipeline_run add column max_screened_at timestamptz")

    op.execute(
        """
        create table meta.purged_response_count (
          purge_date date not null,
          survey_key text not null,
          reason     text not null
            check (reason in ('underage', 'no_consent', 'screener_incomplete')),
          responses  int not null check (responses >= 0),
          primary key (purge_date, survey_key, reason)
        )
        """
    )
    op.execute(
        """
        create table audit.privacy_action (
          action_id     bigint generated always as identity primary key,
          action_type   text not null check (action_type in (
            'screen_purge', 'erasure', 'retention_tokenize', 'retention_delete',
            'key_rotation', 'restore_replay')),
          actor         text not null,
          target        jsonb not null,
          rows_affected jsonb,
          started_at    timestamptz not null,
          finished_at   timestamptz,
          run_id        text
        )
        """
    )
    op.execute(
        """
        create function audit.refuse_change() returns trigger language plpgsql as $$
        begin
          raise exception 'audit.privacy_action is append-only (% refused)', tg_op;
        end $$
        """
    )
    op.execute(
        "create trigger privacy_action_append_only before update or delete on audit.privacy_action "
        "for each row execute function audit.refuse_change()"
    )
    op.execute(
        "create trigger privacy_action_no_truncate before truncate on audit.privacy_action "
        "for each statement execute function audit.refuse_change()"
    )

    # ---- ingest_rw: insert only the columns the receiver sets
    op.execute("revoke insert on raw.response_event from ingest_rw")
    op.execute(f"grant insert ({INGEST_COLUMNS}) on raw.response_event to ingest_rw")

    # ---- privacy_admin: the gate, retention and erasure (ADR 0002)
    op.execute("grant usage on schema raw, privacy, meta, audit to privacy_admin")
    op.execute(f"grant usage on schema {DBT_SCHEMAS} to privacy_admin")
    op.execute("grant select on all tables in schema raw, privacy, meta to privacy_admin")
    op.execute(
        "alter default privileges in schema privacy, meta grant select on tables to privacy_admin"
    )
    op.execute("grant delete on raw.response_event to privacy_admin")
    # it may change the screening columns of an event and nothing else about it
    op.execute("grant update (screen_state, screened_at) on raw.response_event to privacy_admin")
    op.execute("alter default privileges in schema privacy grant delete on tables to privacy_admin")
    op.execute("grant insert, update on meta.purged_response_count to privacy_admin")
    op.execute("grant insert on audit.privacy_action to privacy_admin")
    op.execute("grant select on audit.privacy_action to privacy_admin")
    # it removes what a failing response left in the dbt layers (a response that passed, then failed)
    op.execute(f"grant select, delete on all tables in schema {DBT_SCHEMAS} to privacy_admin")
    op.execute(
        f"alter default privileges for role transform_rw in schema {DBT_SCHEMAS} "
        "grant select, delete on tables to privacy_admin"
    )
    # nobody else reads or writes the new tables. The default privileges set in migration 0001 give
    # transform_rw insert and update on every new meta table: for the purge counts that would let the
    # pipeline forge the only trace of deleted responses, so they are taken back (read stays).
    op.execute("revoke all on meta.purged_response_count, audit.privacy_action from public")
    op.execute("revoke insert, update on meta.purged_response_count from transform_rw")


def downgrade() -> None:
    op.execute(f"revoke select, delete on all tables in schema {DBT_SCHEMAS} from privacy_admin")
    op.execute(
        f"alter default privileges for role transform_rw in schema {DBT_SCHEMAS} "
        "revoke select, delete on tables from privacy_admin"
    )
    op.execute("drop trigger if exists privacy_action_no_truncate on audit.privacy_action")
    op.execute("drop trigger if exists privacy_action_append_only on audit.privacy_action")
    op.execute("drop table if exists audit.privacy_action")
    op.execute("drop function if exists audit.refuse_change()")
    op.execute("drop table if exists meta.purged_response_count")
    op.execute("alter table meta.pipeline_run drop column if exists max_screened_at")
    op.execute("drop index if exists raw.response_event_screened_idx")
    op.execute("drop index if exists raw.response_event_pending_idx")
    op.execute(
        "alter table raw.response_event drop constraint screened_has_a_time, "
        "drop column screened_at, drop column screen_state"
    )
    op.execute("revoke insert on raw.response_event from ingest_rw")
    op.execute("grant insert on raw.response_event to ingest_rw")
    # privacy_admin keeps its cluster-wide role; its grants on the dropped objects went with them
    for schema in ("raw", "privacy", "meta", "audit"):
        op.execute(f"revoke all on all tables in schema {schema} from privacy_admin")
    op.execute("revoke usage on schema raw, privacy, meta, audit from privacy_admin")
    op.execute(f"revoke usage on schema {DBT_SCHEMAS} from privacy_admin")
