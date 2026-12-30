"""meta.pipeline_run: what the run recorder writes, against a real Postgres."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from orchestration.pipeline_run import (
    MAX_ERROR_CHARS,
    record_failure,
    record_success,
    trigger_of,
)
from orchestration.warehouse import Warehouse

pytestmark = pytest.mark.db


def test_trigger_comes_from_the_run_tags() -> None:
    assert trigger_of({"dagster/sensor_name": "transform_sensor"}) == "sensor"
    assert trigger_of({"dagster/schedule_name": "nightly"}) == "schedule"
    assert trigger_of({"dagster/backfill": "abc"}) == "backfill"
    assert trigger_of({"queue": "transform"}) == "manual"


@pytest.fixture
def engine(db: Engine, tmp_path: Path):  # type: ignore[no-untyped-def]
    password = tmp_path / "pw"
    password.write_text(db.url.password or "", encoding="utf-8")
    engine = Warehouse(
        host=db.url.host or "127.0.0.1",
        port=db.url.port or 5432,
        dbname=db.url.database or "",
        user=db.url.username or "postgres",
        password_file=str(password),
        role="transform_rw",  # the role that runs in production
    ).engine()
    yield engine
    engine.dispose()
    with db.begin() as conn:
        conn.execute(
            text(
                "truncate meta.pipeline_run, raw.response_event, privacy.event_respondent, privacy.event_band"
            )
        )
        conn.execute(
            text(
                "drop schema if exists staging cascade; create schema staging authorization transform_rw"
            )
        )


def add_events(db: Engine, count: int, *, response_prefix: str, received_at: datetime) -> None:
    with db.begin() as conn:
        for index in range(count):
            conn.execute(
                text(
                    """
                    insert into raw.response_event
                      (source_system, source_instance, ingest_channel, source_survey_id,
                       source_response_id, source_event_id, event_type, dedupe_key, received_at,
                       payload, payload_sha256, signature_status, screen_state, screened_at)
                    values ('formbricks', 'formbricks_main', 'webhook', 's1', :resp, :eid, 'responseCreated',
                            :key, :at, '{}', '\\x00', 'valid', 'passed', :at)
                    """
                ),
                {
                    "resp": f"{response_prefix}{index // 2}",  # two events per response
                    "eid": f"{response_prefix}e{index}",
                    "key": f"formbricks:formbricks_main:{response_prefix}{index}",
                    "at": received_at,
                },
            )


def stage(db: Engine) -> None:
    """The one staging table the recorder reads to learn what the run covered (what dbt screened-read)."""
    with db.begin() as conn:
        conn.execute(text("drop table if exists staging.stg_events"))
        conn.execute(
            text(
                "create table staging.stg_events as "
                "select event_id, received_at, screened_at from raw.response_event"
            )
        )
        conn.execute(text("alter table staging.stg_events owner to transform_rw"))


def test_success_row_counts_what_the_run_covered(db: Engine, engine: Engine) -> None:
    base = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
    started = datetime.now(UTC) - timedelta(minutes=1)
    add_events(db, 10, response_prefix="a", received_at=base)  # 10 events, 5 responses
    stage(db)
    first = record_success(
        engine, run_id="run-1", job_name="transform_15min", trigger="sensor", started_at=started
    )
    assert (first.events_in, first.responses_upserted, first.max_received_at) == (10, 5, base)

    # nothing new: the next run covers nothing
    second = record_success(
        engine, run_id="run-2", job_name="transform_15min", trigger="sensor", started_at=started
    )
    assert (second.events_in, second.responses_upserted) == (0, 0)

    # new events arrive: only they are counted
    add_events(
        db, 6, response_prefix="b", received_at=base + timedelta(minutes=5)
    )  # 6 events, 3 responses
    stage(db)
    third = record_success(
        engine, run_id="run-3", job_name="transform_15min", trigger="schedule", started_at=started
    )
    assert (third.events_in, third.responses_upserted) == (6, 3)

    with db.connect() as conn:
        stored = conn.execute(
            text(
                "select run_id, job_name, trigger, status, events_in, responses_upserted, rows_quarantined, "
                "error_class from meta.pipeline_run order by run_id"
            )
        ).all()
    assert [tuple(r) for r in stored] == [
        ("run-1", "transform_15min", "sensor", "succeeded", 10, 5, 0, None),
        ("run-2", "transform_15min", "sensor", "succeeded", 0, 0, 0, None),
        ("run-3", "transform_15min", "schedule", "succeeded", 6, 3, 0, None),
    ]


def test_another_jobs_runs_do_not_move_this_jobs_baseline(db: Engine, engine: Engine) -> None:
    base = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
    started = datetime.now(UTC)
    add_events(db, 4, response_prefix="c", received_at=base)
    stage(db)
    record_success(
        engine, run_id="nightly-1", job_name="nightly", trigger="schedule", started_at=started
    )
    stats = record_success(
        engine, run_id="t-1", job_name="transform_15min", trigger="sensor", started_at=started
    )
    assert stats.events_in == 4


def test_a_failed_run_is_recorded_with_a_truncated_message(db: Engine, engine: Engine) -> None:
    record_failure(
        engine,
        run_id="bad-1",
        job_name="transform_15min",
        trigger="sensor",
        started_at=datetime.now(UTC),
        error_class="run_failed",
        error_message="x" * 5000,
    )
    with db.connect() as conn:
        row = conn.execute(
            text(
                "select status, error_class, length(error_message), events_in, finished_at is not null "
                "from meta.pipeline_run where run_id = 'bad-1'"
            )
        ).one()
    assert tuple(row) == ("failed", "run_failed", MAX_ERROR_CHARS, None, True)


def test_recording_the_same_run_twice_updates_one_row(db: Engine, engine: Engine) -> None:
    started = datetime.now(UTC)
    record_failure(engine, run_id="r", job_name="transform_15min", trigger="manual", started_at=started,
                   error_class="run_failed", error_message="first")  # fmt: skip
    add_events(db, 2, response_prefix="d", received_at=datetime(2026, 5, 1, tzinfo=UTC))
    stage(db)
    record_success(
        engine, run_id="r", job_name="transform_15min", trigger="manual", started_at=started
    )
    with db.connect() as conn:
        rows = conn.execute(
            text("select status, error_message from meta.pipeline_run where run_id = 'r'")
        ).all()
    assert [tuple(r) for r in rows] == [("succeeded", None)]
