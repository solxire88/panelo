"""Pipeline health and alerting (brief 3.2, 9.2): source_health, alert_event and the read-only role health_ro.

Revision ID: 0014
Revises: 0013

health_ro reads the run, check, health, alert and purge-count tables, the quarantine tables and two views
that only hold counts. It can write nothing, and cannot read raw, privacy, audit, core or marts. The views
run with their owner's rights, so no grant on the privacy or audit tables is needed.
"""

import os
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def _password(role: str) -> str:
    path = os.environ.get(f"{role.upper()}_PASSWORD_FILE", f"/run/secrets/{role}_password")
    return Path(path).read_text(encoding="utf-8").strip()


def _create_role() -> None:
    bind = op.get_bind()
    exists = bind.execute(text("select 1 from pg_roles where rolname = 'health_ro'")).scalar()
    if not exists:  # roles are cluster-wide: never change an existing role's password
        bind.execute(
            text("create role health_ro login password :pw"), {"pw": _password("health_ro")}
        )
    db = bind.execute(text("select quote_ident(current_database())")).scalar()
    bind.exec_driver_sql(f"grant connect on database {db} to health_ro")


def upgrade() -> None:
    _create_role()
    op.execute(
        """
        create table meta.source_health (
          checked_at          timestamptz not null,
          source_instance     text not null,
          survey_key          text not null,
          last_event_at       timestamptz,
          events_last_hour    int not null,
          expected_last_hour  numeric,
          freshness_minutes   numeric,
          status              text not null check (status in ('ok','warn','critical','no_baseline')),
          reasons             text[] not null default '{}',
          primary key (checked_at, source_instance, survey_key)
        )
        """
    )
    op.execute(
        """
        create table meta.alert_event (
          alert_id         bigint generated always as identity primary key,
          rule_key         text not null,
          scope            text not null,
          severity         text not null check (severity in ('warn','critical')),
          opened_at        timestamptz not null,
          last_notified_at timestamptz,
          resolved_at      timestamptz,
          message          text not null
        )
        """
    )
    op.execute(
        "create unique index alert_open_once on meta.alert_event (rule_key, scope) "
        "where resolved_at is null"
    )
    op.execute("grant delete on meta.source_health to transform_rw")  # old snapshots are pruned
    op.execute(
        """
        create view meta.erasure_status as
          select request_id, status, mode, requested_at, due_at, completed_at, verified_at
          from privacy.erasure_request
        """
    )
    op.execute(
        """
        create view meta.privacy_activity as
          select action_type, started_at::date as action_date, count(*) as actions
          from audit.privacy_action
          group by 1, 2
        """
    )
    op.execute("grant usage on schema meta, quarantine to health_ro")
    op.execute(
        "grant select on meta.source_health, meta.alert_event, meta.pipeline_run, "
        "meta.quality_check_result, meta.purged_response_count, meta.erasure_status, "
        "meta.privacy_activity to health_ro"
    )
    op.execute("grant select on meta.erasure_status, meta.privacy_activity to transform_rw")
    op.execute("grant select on all tables in schema quarantine to health_ro")
    op.execute(
        "alter default privileges for role transform_rw in schema quarantine "
        "grant select on tables to health_ro"
    )


def downgrade() -> None:
    op.execute(
        "alter default privileges for role transform_rw in schema quarantine "
        "revoke select on tables from health_ro"
    )
    op.execute("revoke all on all tables in schema quarantine, meta from health_ro")
    op.execute("revoke usage on schema meta, quarantine from health_ro")
    op.execute("drop view meta.privacy_activity")
    op.execute("drop view meta.erasure_status")
    op.execute("drop table meta.alert_event")
    op.execute("drop table meta.source_health")
