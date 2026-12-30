"""The debounced transform sensor (brief section 2.2).

The decision is a plain function of facts, so it is tested without Dagster. The sensor only gathers
the facts: how many raw events are newer than the cursor, and whether a run is in progress.
"""

import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import dagster as dg
from dagster import DagsterRunStatus, RunsFilter
from sqlalchemy import text

if TYPE_CHECKING:  # a typing-only import: dagster does not export this name publicly
    from dagster._core.definitions.unresolved_asset_job_definition import (
        UnresolvedAssetJobDefinition,
    )

from orchestration.warehouse import Warehouse

SENSOR_INTERVAL_SECONDS = 60
MIN_GAP_SECONDS = 300  # a run starts at most every 5 minutes ...
BACKLOG_EVENTS = 2000  # ... unless more than this many events wait,
BACKLOG_GAP_SECONDS = 120  # and then every 2 minutes
IN_PROGRESS = [
    DagsterRunStatus.QUEUED,
    DagsterRunStatus.NOT_STARTED,
    DagsterRunStatus.STARTING,
    DagsterRunStatus.STARTED,
    DagsterRunStatus.CANCELING,
]


@dataclass(frozen=True)
class SensorState:
    last_event_id: int = 0  # the newest raw event id at the last launch
    last_launch_at: float | None = None  # epoch seconds

    @classmethod
    def from_cursor(cls, cursor: str | None) -> "SensorState":
        if not cursor:
            return cls()
        data = json.loads(cursor)
        return cls(int(data["last_event_id"]), data.get("last_launch_at"))

    def to_cursor(self) -> str:
        return json.dumps(
            {"last_event_id": self.last_event_id, "last_launch_at": self.last_launch_at}
        )


@dataclass(frozen=True)
class Decision:
    launch: bool
    reason: str


def decide(
    state: SensorState,
    *,
    now: float,
    new_events: int,
    run_in_progress: bool,
    last_run_failed: bool = False,
) -> Decision:
    """Launch when there are new events, no transform run is in progress, and either 5 minutes have
    passed since the last launch or a big backlog (over 2,000 events) allows a 2 minute gap.

    The cursor moves when a run is launched, so a run that then fails would leave its events behind until
    something new arrived. A failed last run therefore counts as work to do: it is retried on the same gap.
    """
    if new_events <= 0 and not last_run_failed:
        return Decision(False, "no new events since the last run")
    if run_in_progress:
        return Decision(False, "a transform run is already queued or running")
    gap = float("inf") if state.last_launch_at is None else now - state.last_launch_at
    if new_events > BACKLOG_EVENTS:
        if gap < BACKLOG_GAP_SECONDS:
            return Decision(False, f"backlog of {new_events} events, waiting for the 2 minute gap")
        return Decision(True, f"backlog of {new_events} events and the 2 minute gap has passed")
    if new_events <= 0:  # only here because the last run failed
        if gap < MIN_GAP_SECONDS:
            return Decision(False, f"last run failed, retry in about {int(MIN_GAP_SECONDS - gap)}s")
        return Decision(True, "the last run failed and the 5 minute gap has passed: retrying")
    if gap < MIN_GAP_SECONDS:
        wait = int(MIN_GAP_SECONDS - gap)
        return Decision(False, f"{new_events} new events, next run in about {wait}s (5 minute gap)")
    return Decision(True, f"{new_events} new events and the 5 minute gap has passed")


def transform_sensor(job: "UnresolvedAssetJobDefinition") -> dg.SensorDefinition:
    @dg.sensor(
        name="transform_sensor",
        job=job,
        minimum_interval_seconds=SENSOR_INTERVAL_SECONDS,
        default_status=dg.DefaultSensorStatus.RUNNING,
    )
    def sensor(
        context: dg.SensorEvaluationContext, warehouse: Warehouse
    ) -> dg.RunRequest | dg.SkipReason:
        state = SensorState.from_cursor(context.cursor)
        engine = warehouse.engine()
        with engine.connect() as conn:
            newest, new_events = conn.execute(
                text(
                    "select coalesce(max(event_id), 0), "
                    "count(*) filter (where event_id > :cursor) from raw.response_event"
                ),
                {"cursor": state.last_event_id},
            ).one()
        busy = bool(
            context.instance.get_runs(
                filters=RunsFilter(job_name=job.name, statuses=IN_PROGRESS), limit=1
            )
        )
        latest = context.instance.get_runs(filters=RunsFilter(job_name=job.name), limit=1)
        failed = bool(latest) and latest[0].status == DagsterRunStatus.FAILURE
        now = time.time()
        decision = decide(
            state, now=now, new_events=int(new_events), run_in_progress=busy, last_run_failed=failed
        )
        if not decision.launch:
            return dg.SkipReason(decision.reason)
        context.update_cursor(SensorState(int(newest), now).to_cursor())
        return dg.RunRequest(
            run_key=f"events-up-to-{newest}-at-{int(now)}",
            tags={"queue": "transform", "trigger_reason": decision.reason[:100]},
        )

    return sensor
