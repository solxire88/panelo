"""Database tests for the Alembic baseline (task 4).

The database fixtures (throwaway migrated database, role handling) live in the root conftest.py.
Privileges are checked with SET ROLE from the superuser session, which applies the role's grants
exactly as a login would, without needing the role passwords.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.db

INSUFFICIENT_PRIVILEGE = "42501"
UNIQUE_VIOLATION = "23505"

INSERT_EVENT = text(
    """
    insert into raw.response_event
      (source_system, source_instance, ingest_channel, source_survey_id, event_type,
       dedupe_key, payload, payload_sha256, signature_status)
    values ('formbricks', 'formbricks_main', 'webhook', 'survey_1', 'responseCreated',
            :key, '{}', '\\x00', 'valid')
    """
)


@contextmanager
def as_role(engine: Engine, role: str) -> Iterator[Connection]:
    """A connection acting as `role`; everything done in it is rolled back."""
    with engine.connect() as conn:
        conn.exec_driver_sql(f"set role {role}")
        try:
            yield conn
        finally:
            conn.rollback()


def assert_denied(engine: Engine, role: str, sql: str) -> None:
    with as_role(engine, role) as conn, pytest.raises(DBAPIError) as error:
        conn.exec_driver_sql(sql)
    assert error.value.orig.pgcode == INSUFFICIENT_PRIVILEGE  # type: ignore[union-attr]


def assert_allowed(engine: Engine, role: str, sql: str) -> None:
    with as_role(engine, role) as conn:
        conn.exec_driver_sql(sql)


# ---------------------------------------------------------------- structure


def test_schemas_exist(db: Engine) -> None:
    with db.connect() as conn:
        found = set(
            conn.execute(
                text(
                    "select nspname from pg_namespace where nspname !~ '^(pg_|information_schema)'"
                )
            ).scalars()
        )
    expected = {"raw", "privacy", "meta", "audit", "staging", "intermediate", "quarantine"}
    assert expected | {"core", "marts"} <= found


def test_tables_exist(db: Engine) -> None:
    with db.connect() as conn:
        tables = set(
            conn.execute(
                text(
                    "select schemaname || '.' || tablename from pg_tables where schemaname in ('raw', 'meta')"
                )
            ).scalars()
        )
    # migration 0001
    assert {
        "raw.response_event",
        "raw.ingest_batch",
        "meta.pipeline_run",
        "meta.ingest_rejection",
    } <= tables
    # migration 0003, the tables the config loader fills
    assert {
        "meta.survey_config_version",
        "meta.question_version",
        "meta.field_map",
        "meta.scale_label_map",
    } <= tables
    # migration 0004, the age and consent gate
    assert "meta.purged_response_count" in tables
    # migration 0009, the data quality results
    assert "meta.quality_check_result" in tables
    # migration 0013, the replay checksums
    assert "meta.table_checksum" in tables
    # migration 0014, health and alerts
    assert {"meta.source_health", "meta.alert_event"} <= tables
    assert len(tables) == 13


def test_dbt_schemas_are_owned_by_transform_rw(db: Engine) -> None:
    with db.connect() as conn:
        owners = dict(
            conn.execute(
                text(
                    "select nspname, pg_get_userbyid(nspowner) from pg_namespace "
                    "where nspname in ('staging','intermediate','quarantine','core','marts','raw','privacy','meta','audit')"
                )
            ).all()
        )
    for schema in ("staging", "intermediate", "quarantine", "core", "marts"):
        assert owners[schema] == "transform_rw"
    for schema in ("raw", "privacy", "meta", "audit"):
        assert owners[schema] != "transform_rw"


def test_application_roles_can_log_in(db: Engine) -> None:
    with db.connect() as conn:
        rows = conn.execute(
            text(
                "select rolname, rolcanlogin, rolsuper from pg_roles where rolname in ('ingest_rw','transform_rw','bi_ro')"
            )
        ).all()
    assert {r[0] for r in rows} == {"ingest_rw", "transform_rw", "bi_ro"}
    assert all(login and not superuser for _, login, superuser in rows)


def test_only_transform_rw_may_create_temporary_tables(db: Engine) -> None:
    with db.connect() as conn:
        allowed = {
            role: conn.execute(
                text("select has_database_privilege(:r, current_database(), 'temporary')"),
                {"r": role},
            ).scalar()
            for role in ("transform_rw", "ingest_rw", "bi_ro")
        }
    assert allowed == {"transform_rw": True, "ingest_rw": False, "bi_ro": False}


# ---------------------------------------------------------------- bi_ro (the task's done condition)


@pytest.mark.parametrize(
    "table",
    ["raw.response_event", "raw.ingest_batch", "meta.pipeline_run", "meta.ingest_rejection"],
)
def test_bi_ro_cannot_read_raw_or_meta(db: Engine, table: str) -> None:
    assert_denied(db, "bi_ro", f"select * from {table}")


@pytest.mark.parametrize("schema", ["raw", "privacy", "meta", "audit"])
def test_bi_ro_has_no_access_to_protected_schemas(db: Engine, schema: str) -> None:
    with db.connect() as conn:
        allowed = conn.execute(
            text("select has_schema_privilege('bi_ro', :s, 'usage')"), {"s": schema}
        ).scalar()
    assert allowed is False


def test_bi_ro_reads_a_table_transform_rw_creates_in_marts(db: Engine) -> None:
    with db.connect() as conn:
        try:
            conn.exec_driver_sql("set role transform_rw")
            conn.exec_driver_sql("create table marts.smoke as select 1 as x")
            conn.exec_driver_sql("set role bi_ro")
            assert conn.exec_driver_sql("select x from marts.smoke").scalar() == 1
            with pytest.raises(DBAPIError) as error:
                conn.exec_driver_sql("insert into marts.smoke values (2)")
            assert error.value.orig.pgcode == INSUFFICIENT_PRIVILEGE  # type: ignore[union-attr]
        finally:
            conn.rollback()


# ---------------------------------------------------------------- ingest_rw


def test_ingest_rw_can_insert_but_not_read(db: Engine) -> None:
    with as_role(db, "ingest_rw") as conn:
        conn.execute(INSERT_EVENT, {"key": "k1"})
    assert_denied(db, "ingest_rw", "select * from raw.response_event")
    assert_denied(db, "ingest_rw", "select * from meta.ingest_rejection")


def test_ingest_rw_can_record_rejections_and_finish_batches(db: Engine) -> None:
    batch = (
        "insert into raw.ingest_batch (batch_id, source_system, source_instance, channel, status) "
        "values (gen_random_uuid(), 'limesurvey', 'ls_main', 'pull', 'running')"
    )
    assert_allowed(
        db,
        "ingest_rw",
        "insert into meta.ingest_rejection (path, reason) values ('/hooks/x', 'bad_signature')",
    )
    assert_allowed(db, "ingest_rw", batch)
    # Updating needs no read of other rows here, but WHERE columns need select: update everything.
    with as_role(db, "ingest_rw") as conn:
        conn.exec_driver_sql(batch)
        conn.exec_driver_sql(
            "update raw.ingest_batch set status = 'succeeded', finished_at = now()"
        )


def test_ingest_rw_cannot_change_or_delete_events_or_touch_other_tables(db: Engine) -> None:
    assert_denied(db, "ingest_rw", "update raw.response_event set source_instance = 'x'")
    assert_denied(db, "ingest_rw", "delete from raw.response_event")
    assert_denied(
        db,
        "ingest_rw",
        "insert into meta.pipeline_run (run_id, job_name, trigger, status, started_at) values ('r','j','t','s', now())",
    )
    assert_denied(db, "ingest_rw", "create table raw.x (a int)")


# ---------------------------------------------------------------- transform_rw


def test_transform_rw_reads_raw_but_cannot_change_it(db: Engine) -> None:
    assert_allowed(db, "transform_rw", "select count(*) from raw.response_event")
    assert_allowed(db, "transform_rw", "select count(*) from meta.ingest_rejection")
    assert_denied(db, "transform_rw", "update raw.response_event set source_instance = 'x'")
    assert_denied(db, "transform_rw", "delete from raw.response_event")
    assert_denied(db, "transform_rw", "truncate raw.response_event")
    assert_denied(db, "transform_rw", "drop table raw.response_event")
    assert_denied(db, "transform_rw", "create table raw.x (a int)")


def test_transform_rw_writes_run_log_and_owns_dbt_schemas(db: Engine) -> None:
    assert_allowed(
        db,
        "transform_rw",
        "insert into meta.pipeline_run (run_id, job_name, trigger, status, started_at) "
        "values ('r1', 'transform_15min', 'sensor', 'started', now())",
    )
    assert_allowed(db, "transform_rw", "create table staging.t (a int)")
    assert_allowed(db, "transform_rw", "create table core.t (a int)")


# ---------------------------------------------------------------- idempotency base (task 9 builds on it)


def test_duplicate_dedupe_key_leaves_one_row(db: Engine) -> None:
    # No conflict target: naming (dedupe_key) makes Postgres check SELECT on that column, which
    # ingest_rw deliberately lacks. The receiver (task 8) must use this form.
    on_conflict = text(INSERT_EVENT.text + " on conflict do nothing")
    with db.connect() as conn:
        try:
            conn.exec_driver_sql("set role ingest_rw")
            conn.execute(on_conflict, {"key": "dup"})
            conn.execute(on_conflict, {"key": "dup"})
            conn.exec_driver_sql("reset role")
            count = conn.execute(
                text("select count(*) from raw.response_event where dedupe_key = 'dup'")
            ).scalar()
            assert count == 1
        finally:
            conn.rollback()


def test_conflict_target_form_is_denied_without_select(db: Engine) -> None:
    named = INSERT_EVENT.text + " on conflict (dedupe_key) do nothing"
    with as_role(db, "ingest_rw") as conn, pytest.raises(DBAPIError) as error:
        conn.execute(text(named), {"key": "named"})
    assert error.value.orig.pgcode == INSUFFICIENT_PRIVILEGE  # type: ignore[union-attr]


def test_plain_duplicate_insert_is_rejected(db: Engine) -> None:
    with as_role(db, "ingest_rw") as conn:
        conn.execute(INSERT_EVENT, {"key": "dup2"})
        with pytest.raises(DBAPIError) as error:
            conn.execute(INSERT_EVENT, {"key": "dup2"})
    assert error.value.orig.pgcode == UNIQUE_VIOLATION  # type: ignore[union-attr]


# ---------------------------------------------------------------- migration mechanics


def test_upgrade_downgrade_upgrade(
    role_secrets: None,
    throwaway_database: Callable[[], AbstractContextManager[Engine]],
    run_alembic: Callable[[Engine, str, str], None],
) -> None:
    with throwaway_database() as engine:
        run_alembic(engine, "upgrade", "head")
        run_alembic(engine, "downgrade", "base")
        with engine.connect() as conn:
            left = conn.execute(
                text(
                    "select count(*) from pg_namespace "
                    "where nspname in ('raw','meta','privacy','audit','marts')"
                )
            ).scalar()
        assert left == 0
        run_alembic(engine, "upgrade", "head")
        with engine.connect() as conn:
            assert conn.execute(text("select count(*) from raw.response_event")).scalar() == 0


# ---------------------------------------------------------------- the age and consent gate (migration 0004)

AUDIT_ROW = (
    "insert into audit.privacy_action (action_type, actor, target, started_at) "
    "values ('screen_purge', 'test', '{}', now())"
)


def test_new_events_start_pending_and_unscreened(db: Engine) -> None:
    with db.connect() as conn:
        conn.exec_driver_sql("set role ingest_rw")
        conn.execute(INSERT_EVENT, {"key": "pending1"})
        conn.exec_driver_sql("reset role")
        state = conn.execute(
            text(
                "select screen_state, screened_at from raw.response_event where dedupe_key = 'pending1'"
            )
        ).one()
        conn.rollback()
    assert tuple(state) == ("pending", None)


def test_a_screened_event_must_have_a_time(db: Engine) -> None:
    with db.connect() as conn:
        conn.execute(INSERT_EVENT, {"key": "c1"})
        with pytest.raises(DBAPIError) as error:
            conn.exec_driver_sql(
                "update raw.response_event set screen_state = 'passed' where dedupe_key = 'c1'"
            )
        assert error.value.orig.pgcode == "23514"  # type: ignore[union-attr]
        conn.rollback()


def test_ingest_rw_cannot_pre_mark_an_event_as_screened(db: Engine) -> None:
    """Otherwise a compromised receiver could insert 'passed' rows and skip the gate."""
    for column, value in (("screen_state", "'passed'"), ("screened_at", "now()")):
        with as_role(db, "ingest_rw") as conn, pytest.raises(DBAPIError) as error:
            conn.exec_driver_sql(
                "insert into raw.response_event (source_system, source_instance, ingest_channel, "
                "source_survey_id, event_type, dedupe_key, payload, payload_sha256, signature_status, "
                f"{column}) values ('formbricks', 'i', 'webhook', 's', 'e', 'forged', '{{}}', '\\x00', "
                f"'valid', {value})"
            )
        assert error.value.orig.pgcode == INSUFFICIENT_PRIVILEGE  # type: ignore[union-attr]


def test_privacy_admin_can_delete_events_and_change_only_screening_and_tokenization_columns(
    db: Engine,
) -> None:
    with db.connect() as conn:
        conn.execute(INSERT_EVENT, {"key": "pa1"})
        conn.exec_driver_sql("set role privacy_admin")
        conn.exec_driver_sql(
            "update raw.response_event set screen_state = 'passed', screened_at = now() "
            "where dedupe_key = 'pa1'"
        )
        conn.exec_driver_sql("delete from raw.response_event where dedupe_key = 'pa1'")
        conn.rollback()
    # retention tokenization (migration 0008): the payload and its pii state, and nothing else about the event
    assert_allowed(
        db,
        "privacy_admin",
        "update raw.response_event set payload = '{}', pii_state = 'tokenized', "
        "pii_tokenized_at = now() where dedupe_key = 'x'",
    )
    for sql in (
        "update raw.response_event set source_response_id = 'edited' where dedupe_key = 'x'",
        "update raw.response_event set received_at = now() where dedupe_key = 'x'",
        "update raw.response_event set payload_sha256 = '\\x01' where dedupe_key = 'x'",
        "update raw.response_event set dedupe_key = 'y' where dedupe_key = 'x'",
        "insert into raw.ingest_batch (batch_id, source_system, source_instance, channel, status) "
        "values (gen_random_uuid(), 'f', 'i', 'pull', 'running')",
        "create table raw.nope (a int)",
    ):
        assert_denied(db, "privacy_admin", sql)


def test_the_audit_log_is_append_only_for_everyone(db: Engine) -> None:
    # its writer has no update or delete privilege at all ...
    assert_allowed(db, "privacy_admin", AUDIT_ROW)
    assert_denied(db, "privacy_admin", "update audit.privacy_action set actor = 'x'")
    assert_denied(db, "privacy_admin", "delete from audit.privacy_action")
    # ... and even the table owner or superuser is stopped by the trigger
    with db.connect() as conn:
        conn.exec_driver_sql(AUDIT_ROW)
        for statement in (
            "update audit.privacy_action set actor = 'x'",
            "delete from audit.privacy_action",
            "truncate audit.privacy_action",
        ):
            with pytest.raises(DBAPIError) as error:
                conn.exec_driver_sql(statement)
            assert "append-only" in str(error.value.orig), statement
            conn.rollback()
            conn.exec_driver_sql(AUDIT_ROW)
        conn.rollback()


def test_only_privacy_admin_writes_the_audit_log_and_the_purge_counts(db: Engine) -> None:
    count_row = (
        "insert into meta.purged_response_count (purge_date, survey_key, reason, responses) "
        "values (current_date, 's', 'underage', 1)"
    )
    assert_allowed(db, "privacy_admin", count_row)
    assert_allowed(db, "privacy_admin", AUDIT_ROW)
    for role in ("transform_rw", "ingest_rw", "bi_ro"):
        assert_denied(db, role, AUDIT_ROW)
        assert_denied(db, role, count_row)
    assert_denied(db, "bi_ro", "select * from audit.privacy_action")
    assert_denied(db, "bi_ro", "select * from meta.purged_response_count")
    assert_denied(db, "ingest_rw", "select * from audit.privacy_action")


def test_transform_rw_still_cannot_touch_raw_and_privacy_admin_can_clean_the_dbt_layers(
    db: Engine,
) -> None:
    assert_denied(db, "transform_rw", "update raw.response_event set screen_state = 'passed'")
    with db.connect() as conn:
        conn.exec_driver_sql("set role transform_rw")
        conn.exec_driver_sql("create table staging.gate_probe as select 1 as id")
        conn.exec_driver_sql("reset role")
        conn.exec_driver_sql("set role privacy_admin")
        conn.exec_driver_sql(
            "delete from staging.gate_probe"
        )  # allowed: default privileges follow dbt's tables
        conn.rollback()
