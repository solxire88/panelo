"""Code location entry point: `dagster api grpc -m orchestration.definitions`."""

import dagster as dg

from orchestration.dbt_project import dbt_resource, survey_dbt_models
from orchestration.erasure import erasure_sensor, run_erasures
from orchestration.gate import screen_and_pseudonymize
from orchestration.health import (
    heartbeat,
    heartbeat_job,
    heartbeat_schedule,
    monitor_job,
    monitor_schedule,
    source_health,
)
from orchestration.pipeline_run import failure_sensor, record_pipeline_run
from orchestration.pulls import (
    limesurvey_pull,
    pull_job,
    pull_schedule,
    reconcile_job,
    reconcile_schedule,
    reconciliation,
)
from orchestration.quality import soda_contracts
from orchestration.retention import retention_job, retention_schedule, retention_tokenize
from orchestration.sensors import transform_sensor
from orchestration.warehouse import Warehouse

# One run at a time for everything tagged queue=transform (infra/deploy/dagster/dagster.yaml): the
# 15-minute transform, the nightly build and erasure never overlap (ADR 0004).
transform_15min = dg.define_asset_job(
    name="transform_15min",
    selection=dg.AssetSelection.assets(
        screen_and_pseudonymize, survey_dbt_models, soda_contracts, record_pipeline_run
    ),
    tags={"queue": "transform"},
    description="The age and consent gate, then dbt build of the models and tests, then a run row.",
)

# A full rebuild every night, also when nothing new arrived: a config change reaches the marts, quality flags
# are rescored against the last 30 days, and the dbt tests run as a drift check (brief 2.2).
nightly_schedule = dg.ScheduleDefinition(
    name="transform_nightly",
    job=transform_15min,
    cron_schedule="30 2 * * *",
    execution_timezone="Europe/Paris",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)

# Right to erasure: same queue tag, so an erasure never overlaps a transform.
erasure = dg.define_asset_job(
    name="erasure",
    selection=dg.AssetSelection.assets(run_erasures),
    tags={"queue": "transform"},
    description="Run the open erasure requests and second-verify the finished ones.",
)

defs = dg.Definitions(
    assets=[
        screen_and_pseudonymize,
        survey_dbt_models,
        record_pipeline_run,
        soda_contracts,
        run_erasures,
        retention_tokenize,
        limesurvey_pull,
        reconciliation,
        source_health,
        heartbeat,
    ],
    jobs=[
        transform_15min,
        erasure,
        retention_job,
        pull_job,
        reconcile_job,
        monitor_job,
        heartbeat_job,
    ],
    schedules=[
        retention_schedule,
        pull_schedule,
        reconcile_schedule,
        nightly_schedule,
        monitor_schedule,
        heartbeat_schedule,
    ],
    sensors=[
        transform_sensor(transform_15min),
        failure_sensor(transform_15min),
        erasure_sensor(erasure),
    ],
    resources={
        "dbt": dbt_resource(),
        "warehouse": Warehouse(),  # transform_rw: dbt and the run recorder
        "ingest_warehouse": Warehouse(  # ingest_rw: the pull connectors append to raw, nothing else
            user="ingest_rw",
            password_file="/run/secrets/ingest_rw_password",  # noqa: S106 (a path)
        ),
        "privacy_warehouse": Warehouse(  # privacy_admin: only the gate uses it
            user="privacy_admin",
            password_file="/run/secrets/privacy_admin_password",  # noqa: S106 (a path)
        ),
    },
)
