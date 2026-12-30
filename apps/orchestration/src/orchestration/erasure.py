"""The erasure job and its sensor (brief section 8.5).

The job carries the tag queue=transform, the same as transform_15min: the run queue allows one such run
at a time, so an erasure never overlaps a transform (a transform that read raw before an erasure committed
could write the erased person back). The gate and the erasure also share a database lock.
"""

import os
from typing import TYPE_CHECKING

import dagster as dg
from dagster import DagsterRunStatus, RunsFilter

from orchestration.warehouse import Warehouse
from privacy.erasure import open_work, run_pending_erasures, verify_due
from privacy.pseudonym import load_hmac_key

if TYPE_CHECKING:  # a typing-only import: dagster does not export this name publicly
    from dagster._core.definitions.unresolved_asset_job_definition import (
        UnresolvedAssetJobDefinition,
    )

IN_PROGRESS = [
    DagsterRunStatus.QUEUED,
    DagsterRunStatus.NOT_STARTED,
    DagsterRunStatus.STARTING,
    DagsterRunStatus.STARTED,
]


@dg.asset(
    key=["privacy", "erasure"],
    group_name="privacy",
    description=(
        "Runs the open right-to-erasure requests (delete mode) and second-verifies the finished ones "
        "after a transform ran since."
    ),
)
def run_erasures(
    context: dg.AssetExecutionContext, privacy_warehouse: Warehouse
) -> dg.MaterializeResult[None]:
    key = load_hmac_key(os.environ.get("HMAC_KEY_FILE", "/run/secrets/hmac_key_v1"))
    engine = privacy_warehouse.engine()
    reports = run_pending_erasures(engine, key, run_id=context.run.run_id)
    verified = verify_due(engine)
    return dg.MaterializeResult(  # counts only: never an identifier
        metadata={
            "requests_run": len(reports),
            "requests_completed": sum(r.status == "completed" for r in reports),
            "requests_no_match": sum(r.status == "no_match" for r in reports),
            "requests_verified": len(verified),
        }
    )


def erasure_sensor(job: "UnresolvedAssetJobDefinition") -> dg.SensorDefinition:
    @dg.sensor(
        name="erasure_sensor",
        job=job,
        minimum_interval_seconds=60,
        default_status=dg.DefaultSensorStatus.RUNNING,
    )
    def sensor(
        context: dg.SensorEvaluationContext, privacy_warehouse: Warehouse
    ) -> dg.RunRequest | dg.SkipReason:
        if context.instance.get_runs(
            filters=RunsFilter(job_name=job.name, statuses=IN_PROGRESS), limit=1
        ):
            return dg.SkipReason("an erasure run is already queued or running")
        if not open_work(privacy_warehouse.engine()):
            return dg.SkipReason("no erasure request waiting")
        return dg.RunRequest(tags={"queue": "transform"})

    return sensor
