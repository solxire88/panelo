"""Task 12: the Dagster job and sensor, run for real against a Postgres.

`transform_15min` executes `dbt build` through dagster-dbt as transform_rw and then records the run in
meta.pipeline_run. The sensor is evaluated against real raw events with a real cursor. Nothing is mocked
except the clock, which the sensor's decision function takes as an argument.
"""

import time
from collections import Counter
from pathlib import Path
from typing import Any

import dagster as dg
import pytest
from dagster import DagsterInstance, DagsterRunStatus
from sqlalchemy import text
from sqlalchemy.engine import Engine
from tests.support.pipeline import (
    NUMERIC,
    TEST_HMAC_HEX,
    TEST_HMAC_KEY,
    dbt_env,
    expected_question_counts,
    fact_counts,
    load_config,
    numeric_distribution,
    privacy_engine,
    rows,
    send_batch,
)

from orchestration.dbt_project import dbt_resource, survey_dbt_models
from orchestration.definitions import erasure, transform_15min
from orchestration.erasure import erasure_sensor, run_erasures
from orchestration.gate import screen_and_pseudonymize
from orchestration.pipeline_run import failure_sensor, record_pipeline_run
from orchestration.quality import soda_contracts
from orchestration.sensors import SensorState, transform_sensor
from orchestration.warehouse import Warehouse
from privacy.erasure import request_erasure

pytestmark = pytest.mark.db


@pytest.fixture
def warehouse(db: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Warehouse:
    """Dagster and dbt both talk to the test database, as transform_rw (an operator SETs the role)."""
    for key, value in dbt_env(db, tmp_path).items():
        monkeypatch.setenv(key, value)
    password = tmp_path / "pw"
    password.write_text(db.url.password or "", encoding="utf-8")
    key_file = tmp_path / "hmac_key_v1"
    key_file.write_text(TEST_HMAC_HEX, encoding="utf-8")
    monkeypatch.setenv("HMAC_KEY_FILE", str(key_file))
    return Warehouse(
        host=db.url.host or "127.0.0.1",
        port=db.url.port or 5432,
        dbname=db.url.database or "",
        user=db.url.username or "postgres",
        password_file=str(password),
        role="transform_rw",
    )


@pytest.fixture(autouse=True)
def clean(db: Engine):  # type: ignore[no-untyped-def]
    yield
    with db.begin() as conn:
        conn.execute(
            text(
                "truncate raw.response_event, privacy.event_respondent, privacy.event_band, meta.pipeline_run, "
                "meta.ingest_rejection, "
                "meta.purged_response_count, privacy.suppression, privacy.erasure_request"
            )
        )
    # dbt-built tables are rebuilt or incrementally filled: reset them so tests do not leak into each other
    with db.begin() as conn:
        for schema in ("staging", "intermediate", "core"):
            tables = (
                conn.execute(
                    text("select tablename from pg_tables where schemaname = :s"), {"s": schema}
                )
                .scalars()
                .all()
            )
            for table in tables:
                conn.execute(text(f'drop table "{schema}"."{table}" cascade'))
            views = (
                conn.execute(
                    text("select viewname from pg_views where schemaname = :s"), {"s": schema}
                )
                .scalars()
                .all()
            )
            for view in views:
                conn.execute(text(f'drop view "{schema}"."{view}" cascade'))


def privacy_resource(warehouse: Warehouse) -> Warehouse:
    return Warehouse(
        host=warehouse.host,
        port=warehouse.port,
        dbname=warehouse.dbname,
        user=warehouse.user,
        password_file=warehouse.password_file,
        role="privacy_admin",
    )


def definitions(warehouse: Warehouse) -> dg.Definitions:
    return dg.Definitions(
        assets=[
            screen_and_pseudonymize,
            survey_dbt_models,
            soda_contracts,
            record_pipeline_run,
            run_erasures,
        ],
        jobs=[transform_15min, erasure],
        resources={
            "dbt": dbt_resource(),
            "warehouse": warehouse,
            "privacy_warehouse": privacy_resource(warehouse),
        },
    )


def run_job(
    warehouse: Warehouse, instance: DagsterInstance, **kwargs: Any
) -> dg.ExecuteInProcessResult:
    return (
        definitions(warehouse)
        .resolve_job_def("transform_15min")
        .execute_in_process(instance=instance, **kwargs)
    )


def test_the_job_builds_the_models_and_records_every_run(
    db: Engine, warehouse: Warehouse, secrets_dir: Path, tmp_path: Path
) -> None:
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=3, count=60)
    instance = DagsterInstance.ephemeral()

    first = run_job(warehouse, instance, tags={"dagster/sensor_name": "transform_sensor"})
    assert first.success
    assert fact_counts(db) == expected_question_counts(truth)
    for question_key, field in NUMERIC.items():
        wanted = Counter(line[field] for line in truth if line[field] is not None)
        assert numeric_distribution(db, question_key) == wanted

    run_rows = rows(
        db,
        "select job_name, trigger, status, events_in, responses_upserted, rows_quarantined, "
        "max_received_at is not null, started_at <= finished_at, error_class from meta.pipeline_run",
    )
    assert run_rows == [("transform_15min", "sensor", "succeeded", 240, 60, 0, True, True, None)]

    # the run left its dbt test and Soda contract results, all passing
    results = rows(
        db,
        "select tool, status, count(*) from meta.quality_check_result "
        f"where run_id = '{first.dagster_run.run_id}' group by 1, 2 order by 1, 2",
    )
    assert {tool for tool, _, _ in results} == {"dbt", "soda"}
    assert {status for _, status, _ in results} == {"pass"}

    # nothing new arrived: the next run covers nothing and says so
    second = run_job(warehouse, instance)
    assert second.success
    assert rows(
        db,
        "select trigger, events_in, responses_upserted from meta.pipeline_run "
        "where run_id = :r".replace(":r", f"'{second.run_id}'"),
    ) == [("manual", 0, 0)]

    # ten more responses: only they are counted, and the facts are the sum of both batches
    more = send_batch(db, secrets_dir, tmp_path, seed=4, count=10)
    third = run_job(warehouse, instance)
    assert third.success
    assert rows(
        db,
        f"select events_in, responses_upserted from meta.pipeline_run where run_id = '{third.run_id}'",
    ) == [(40, 10)]
    assert fact_counts(db) == expected_question_counts(truth) + expected_question_counts(more)
    assert rows(db, "select count(*) from meta.pipeline_run") == [(3,)]


def test_the_job_runs_the_gate_before_dbt_and_nothing_failing_reaches_the_marts(
    db: Engine, warehouse: Warehouse, secrets_dir: Path, tmp_path: Path
) -> None:
    load_config(db)
    truth = send_batch(
        db, secrets_dir, tmp_path, seed=26, count=300, defects=frozenset({"screener"})
    )
    outcome = Counter(line["expected_outcome"] for line in truth)
    accepted = [t for t in truth if t["expected_outcome"] == "accepted"]
    assert outcome["purged_underage"] + outcome["purged_no_consent"] > 0

    result = run_job(warehouse, DagsterInstance.ephemeral())
    assert result.success
    gate = result.asset_materializations_for_node("raw__response_event")[0].metadata
    assert (
        gate["responses_purged"].value == outcome["purged_underage"] + outcome["purged_no_consent"]
    )
    assert gate["responses_passed"].value == len(accepted)
    assert gate["responses_pending"].value == outcome["purged_screener_incomplete"]

    # dbt ran after the gate: only accepted responses are in the facts and in the mart
    assert rows(db, "select count(*) from core.fact_response") == [(len(accepted),)]
    liking = [t["liking"] for t in accepted if t["liking"] is not None]
    assert rows(
        db,
        "select coalesce(sum(n_liking), 0), coalesce(sum(liking_sum), 0) from marts.mart_product_scores",
    ) == [(len(liking), sum(liking))]
    assert rows(
        db, f"select count(*) from audit.privacy_action where run_id = '{result.run_id}'"
    ) == [(1,)]
    # the run row counts only events the gate screened this run
    ((events_in,),) = rows(
        db, f"select events_in from meta.pipeline_run where run_id = '{result.run_id}'"
    )
    assert events_in == sum(4 for _ in accepted)


def test_the_hmac_key_appears_in_no_log_no_run_config_no_dbt_artifact_and_no_table(
    db: Engine, warehouse: Warehouse, secrets_dir: Path, tmp_path: Path
) -> None:
    """The pseudonymization key is read from a file by one asset and goes nowhere else."""
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=27, count=20)
    instance = DagsterInstance.ephemeral()
    result = run_job(warehouse, instance)
    assert result.success

    secret = TEST_HMAC_HEX
    # Dagster: every log message, the run config and the run tags
    logs = " ".join(str(record.message) for record in instance.all_logs(result.run_id))
    run = instance.get_run_by_id(result.run_id)
    assert run is not None
    assert secret not in logs
    assert secret not in str(run.run_config)
    assert secret not in str(dict(run.tags))
    assert "hmac_key" not in str(run.run_config).lower()
    # dbt: its artifacts and logs (the target and log paths of this run)
    leaked = [
        str(path)
        for path in tmp_path.rglob("*")
        if path.is_file() and path.name != "hmac_key_v1" and secret.encode() in path.read_bytes()
    ]
    assert leaked == []
    # the database: no table of ours holds the key
    for schema, table, column in rows(
        db,
        "select table_schema, table_name, column_name from information_schema.columns "
        "where table_schema in ('staging', 'intermediate', 'core', 'marts', 'meta', 'audit', 'privacy') "
        "and data_type in ('text', 'character varying', 'jsonb')",
    ):
        found = rows(
            db,
            f'select count(*) from {schema}."{table}" where "{column}"::text like \'%{secret}%\'',
        )
        assert found == [(0,)], f"{schema}.{table}.{column}"


def test_the_erasure_job_erases_then_a_transform_lets_it_be_verified(
    db: Engine, warehouse: Warehouse, secrets_dir: Path, tmp_path: Path
) -> None:
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=28, count=40)
    instance = DagsterInstance.ephemeral()
    assert run_job(warehouse, instance).success
    person = next(t for t in truth if t["liking"] is not None)["panelist_id"]

    sensor = erasure_sensor(erasure)
    context = dg.build_sensor_context(
        instance=instance, resources={"privacy_warehouse": privacy_resource(warehouse)}
    )
    assert isinstance(sensor(context), dg.SkipReason)  # nothing to do yet

    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, person)
    assert isinstance(sensor(context), dg.RunRequest)  # now there is

    result = definitions(warehouse).resolve_job_def("erasure").execute_in_process(instance=instance)
    assert result.success
    metadata = result.asset_materializations_for_node("privacy__erasure")[0].metadata
    assert metadata["requests_run"].value == 1
    assert metadata["requests_completed"].value == 1
    assert rows(
        db,
        f"select status, verified_at is not null from privacy.erasure_request where request_id = '{request_id}'",
    ) == [("completed", False)]
    # the facts lose the person at once; the marts are aggregates and keep them until the next transform run
    assert rows(db, "select count(*) from core.fact_response") == [(len(truth) - 1,)]
    marts_with_person = rows(
        db, "select coalesce(sum(n_liking), 0) from marts.mart_product_scores"
    )[0][0]

    assert run_job(
        warehouse, instance
    ).success  # the next transform run rebuilds the marts without them
    assert rows(db, "select count(*) from core.fact_response") == [(len(truth) - 1,)]
    assert (
        rows(db, "select coalesce(sum(n_liking), 0) from marts.mart_product_scores")[0][0]
        == marts_with_person - 1
    )
    again = definitions(warehouse).resolve_job_def("erasure").execute_in_process(instance=instance)
    assert again.success
    assert rows(
        db,
        f"select verified_at is not null from privacy.erasure_request where request_id = '{request_id}'",
    ) == [(True,)]
    assert rows(db, "select count(*) from privacy.suppression") == [(1,)]


def test_a_failed_run_is_recorded_by_the_failure_sensor(
    db: Engine,
    warehouse: Warehouse,
    secrets_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=5, count=5)
    instance = DagsterInstance.ephemeral()
    monkeypatch.setenv("DBT_PASSWORD", "definitely-not-the-password")

    result = run_job(warehouse, instance, raise_on_error=False)
    assert not result.success
    assert rows(db, "select count(*) from meta.pipeline_run") == [
        (0,)
    ]  # the run never reached the recorder

    sensor = failure_sensor(transform_15min)
    context = dg.build_run_status_sensor_context(
        sensor_name=sensor.name,
        dagster_instance=instance,
        dagster_run=result.dagster_run,
        dagster_event=result.get_run_failure_event(),
        resources={"warehouse": warehouse},
    ).for_run_failure()
    sensor(context)

    ((job_name, status, error_class, message_length, events_in),) = rows(
        db,
        "select job_name, status, error_class, length(error_message), events_in from meta.pipeline_run",
    )
    assert (job_name, status, error_class, events_in) == (
        "transform_15min",
        "failed",
        "run_failed",
        None,
    )
    assert 0 < message_length <= 2000


# ---------------------------------------------------------------- the sensor against real events


def tick(
    warehouse: Warehouse, instance: DagsterInstance, cursor: str | None
) -> tuple[Any, dg.SensorEvaluationContext]:
    context = dg.build_sensor_context(
        instance=instance, resources={"warehouse": warehouse}, cursor=cursor
    )
    return transform_sensor(transform_15min)(context), context


def test_the_sensor_waits_for_events_then_launches_then_debounces(
    db: Engine, warehouse: Warehouse, secrets_dir: Path, tmp_path: Path
) -> None:
    instance = DagsterInstance.ephemeral()

    result, _ = tick(warehouse, instance, None)
    assert isinstance(result, dg.SkipReason)
    assert "no new events" in str(result.skip_message)

    send_batch(db, secrets_dir, tmp_path, seed=6, count=5)
    launched, context = tick(warehouse, instance, None)
    assert isinstance(launched, dg.RunRequest)
    assert launched.tags["queue"] == "transform"
    state = SensorState.from_cursor(context.cursor)
    assert state.last_event_id > 0
    assert state.last_launch_at is not None

    # more events right after: inside the 5 minute gap, so it waits and the cursor does not move
    send_batch(db, secrets_dir, tmp_path, seed=7, count=2)
    waiting, waiting_context = tick(warehouse, instance, context.cursor)
    assert isinstance(waiting, dg.SkipReason)
    assert "5 minute gap" in str(waiting.skip_message)
    assert waiting_context.cursor == context.cursor

    # 6 minutes later it launches again, and the cursor catches up with the newest event
    older = SensorState(state.last_event_id, time.time() - 360)
    relaunched, relaunch_context = tick(warehouse, instance, older.to_cursor())
    assert isinstance(relaunched, dg.RunRequest)
    assert SensorState.from_cursor(relaunch_context.cursor).last_event_id > state.last_event_id


def test_the_sensor_does_not_launch_while_a_transform_run_is_in_progress(
    db: Engine, warehouse: Warehouse, secrets_dir: Path, tmp_path: Path
) -> None:
    send_batch(db, secrets_dir, tmp_path, seed=8, count=3)
    instance = DagsterInstance.ephemeral()
    job = definitions(warehouse).resolve_job_def("transform_15min")
    instance.create_run_for_job(job_def=job, status=DagsterRunStatus.STARTED)

    result, _ = tick(warehouse, instance, None)
    assert isinstance(result, dg.SkipReason)
    assert "already queued or running" in str(result.skip_message)
