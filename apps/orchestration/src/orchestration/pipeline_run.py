"""`meta.pipeline_run`: one row per transform run, written by the run itself (success) or by a
failure sensor (failure). Counts and ids only; no respondent data and no payload goes in here."""

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import dagster as dg
from sqlalchemy import text
from sqlalchemy.engine import Engine

if TYPE_CHECKING:  # a typing-only import: dagster does not export this name publicly
    from dagster._core.definitions.unresolved_asset_job_definition import (
        UnresolvedAssetJobDefinition,
    )

from orchestration.warehouse import Warehouse

MAX_ERROR_CHARS = 2000
TRIGGER_TAGS = (
    ("dagster/sensor_name", "sensor"),
    ("dagster/schedule_name", "schedule"),
    ("dagster/backfill", "backfill"),
)


def trigger_of(tags: dict[str, str]) -> str:
    return next((name for tag, name in TRIGGER_TAGS if tag in tags), "manual")


@dataclass(frozen=True)
class RunStats:
    events_in: int
    responses_upserted: int
    max_received_at: datetime | None
    max_screened_at: datetime | None


# Coverage follows screening: dbt reads an event once the gate has screened it, so "what this run
# covered" is the events screened since the previous successful run, up to the newest one dbt saw.
_STATS = text(
    """
    with prev as (
        select max(max_screened_at) as m from meta.pipeline_run
        where job_name = :job and status = 'succeeded' and run_id <> :run
    ), cur as (
        select max(screened_at) as m from staging.stg_events
    ), covered as (
        select e.source_system, e.source_instance, e.source_survey_id, e.source_response_id,
               e.received_at
        from raw.response_event e, prev, cur
        where e.screen_state in ('passed', 'not_regulated')
          and e.screened_at <= cur.m
          and (prev.m is null or e.screened_at > prev.m)
    )
    select
        (select count(*) from covered),
        (select count(*) from (
            select distinct source_system, source_instance, source_survey_id, source_response_id
            from covered) d),
        (select max(received_at) from covered),
        (select m from cur)
    """
)

_UPSERT = text(
    """
    insert into meta.pipeline_run
      (run_id, job_name, trigger, status, started_at, finished_at, events_in, responses_upserted,
       rows_quarantined, max_received_at, max_screened_at, error_class, error_message, git_sha)
    values (:run, :job, :trigger, :status, :started, :finished, :events_in, :responses,
            :quarantined, :max_received_at, :max_screened_at, :error_class, :error_message,
            :git_sha)
    on conflict (run_id) do update set
      status = excluded.status, finished_at = excluded.finished_at, events_in = excluded.events_in,
      responses_upserted = excluded.responses_upserted,
      rows_quarantined = excluded.rows_quarantined,
      max_received_at = excluded.max_received_at, max_screened_at = excluded.max_screened_at,
      error_class = excluded.error_class,
      error_message = excluded.error_message
    """
)


def _git_sha() -> str | None:
    return os.environ.get("GIT_SHA") or None


def record_success(
    engine: Engine,
    *,
    run_id: str,
    job_name: str,
    trigger: str,
    started_at: datetime,
    finished_at: datetime | None = None,
) -> RunStats:
    with engine.begin() as conn:
        events_in, responses, max_received_at, max_screened_at = conn.execute(
            _STATS, {"job": job_name, "run": run_id}
        ).one()
        conn.execute(
            _UPSERT,
            {
                "run": run_id,
                "job": job_name,
                "trigger": trigger,
                "status": "succeeded",
                "started": started_at,
                "finished": finished_at or datetime.now(UTC),
                "events_in": events_in,
                "responses": responses,
                "quarantined": 0,  # no quarantine rules yet (P2)
                "max_received_at": max_received_at,
                "max_screened_at": max_screened_at,
                "error_class": None,
                "error_message": None,
                "git_sha": _git_sha(),
            },
        )
    return RunStats(int(events_in), int(responses), max_received_at, max_screened_at)


def record_failure(
    engine: Engine,
    *,
    run_id: str,
    job_name: str,
    trigger: str,
    started_at: datetime,
    error_class: str,
    error_message: str,
    finished_at: datetime | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            _UPSERT,
            {
                "run": run_id,
                "job": job_name,
                "trigger": trigger,
                "status": "failed",
                "started": started_at,
                "finished": finished_at or datetime.now(UTC),
                "events_in": None,
                "responses": None,
                "quarantined": None,
                "max_received_at": None,
                "max_screened_at": None,
                "error_class": error_class,
                "error_message": error_message[:MAX_ERROR_CHARS],
                "git_sha": _git_sha(),
            },
        )


def _run_started_at(instance: dg.DagsterInstance, run_id: str) -> datetime:
    stats = instance.get_run_stats(run_id)
    if stats.start_time:
        return datetime.fromtimestamp(stats.start_time, tz=UTC)
    return datetime.now(UTC)


@dg.asset(
    key=["meta", "pipeline_run"],
    deps=[dg.AssetKey(["core", "fact_answer"])],  # fact_answer is downstream of every other model
    group_name="meta",
    description="Records this run in meta.pipeline_run once the dbt models and tests passed.",
)
def record_pipeline_run(
    context: dg.AssetExecutionContext, warehouse: Warehouse
) -> dg.MaterializeResult[Any]:
    run = context.run
    stats = record_success(
        warehouse.engine(),
        run_id=run.run_id,
        job_name=run.job_name,
        trigger=trigger_of(dict(run.tags)),
        started_at=_run_started_at(context.instance, run.run_id),
    )
    return dg.MaterializeResult(
        metadata={
            "events_in": stats.events_in,
            "responses_upserted": stats.responses_upserted,
            "max_received_at": str(stats.max_received_at),
        }
    )


def failure_sensor(job: "UnresolvedAssetJobDefinition") -> dg.SensorDefinition:
    @dg.run_failure_sensor(
        name="record_failed_runs",
        monitored_jobs=[job],
        default_status=dg.DefaultSensorStatus.RUNNING,
    )
    def record_failed_runs(context: dg.RunFailureSensorContext, warehouse: Warehouse) -> None:
        run = context.dagster_run
        record_failure(
            warehouse.engine(),
            run_id=run.run_id,
            job_name=run.job_name,
            trigger=trigger_of(dict(run.tags)),
            started_at=_run_started_at(context.instance, run.run_id),
            error_class="run_failed",
            error_message=context.failure_event.message or "run failed",
        )

    return record_failed_runs
