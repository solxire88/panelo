"""Pull connectors as Dagster jobs: LimeSurvey every 5 minutes, reconciliation nightly (brief 2.2).

Each reads `config/sources/*.yml` and the surveys loaded in meta. With no configured source a run does
nothing. Only counts reach Dagster's metadata.
"""

import os
from pathlib import Path

import dagster as dg

from connectors.jobs import JobReport, client_factory, pull_limesurvey, reconcile
from orchestration.warehouse import Warehouse
from pipeline_common.config.sources import SourceConfig, load_sources


def sources() -> dict[str, SourceConfig]:
    default = Path(__file__).resolve().parents[4] / "config" / "sources"
    return load_sources(Path(os.environ.get("SOURCES_DIR", default)))


def secrets_dir() -> Path:
    return Path(os.environ.get("SECRETS_DIR", "/run/secrets"))


def _result(report: JobReport) -> dg.MaterializeResult[None]:
    if report.errors:  # what could be written was; the failed run makes the rest visible
        raise RuntimeError("; ".join(report.errors))
    return dg.MaterializeResult(
        metadata={
            "surveys": len(report.surveys),
            "responses_read": sum(r.received for r in report.surveys.values()),
            "events_inserted": sum(r.inserted for r in report.surveys.values()),
            "screened_out": sum(r.screened_out for r in report.surveys.values()),
        }
    )


@dg.asset(key=["raw", "limesurvey_pull"], group_name="raw",
          description="Completed LimeSurvey responses after the cursor, written to raw.")  # fmt: skip
def limesurvey_pull(
    warehouse: Warehouse, ingest_warehouse: Warehouse
) -> dg.MaterializeResult[None]:
    return _result(
        pull_limesurvey(
            warehouse.engine(), ingest_warehouse.engine(), sources(), client_factory(secrets_dir())
        )
    )


@dg.asset(key=["raw", "reconciliation"], group_name="raw",
          description="Re-reads each source with `reconcile: daily` and writes what raw is missing.")  # fmt: skip
def reconciliation(warehouse: Warehouse, ingest_warehouse: Warehouse) -> dg.MaterializeResult[None]:
    return _result(
        reconcile(
            warehouse.engine(), ingest_warehouse.engine(), sources(), client_factory(secrets_dir())
        )
    )


pull_job = dg.define_asset_job(
    name="pull_limesurvey",
    selection=dg.AssetSelection.assets(limesurvey_pull),
    tags={"queue": "pull"},
    description="Pull LimeSurvey responses into raw.",
)
reconcile_job = dg.define_asset_job(
    name="reconcile",
    selection=dg.AssetSelection.assets(reconciliation),
    tags={"queue": "pull"},
    description="Daily reconciliation of every source that has one.",
)
pull_schedule = dg.ScheduleDefinition(
    name="pull_limesurvey_5min",
    job=pull_job,
    cron_schedule="*/5 * * * *",
    execution_timezone="Europe/Paris",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)
reconcile_schedule = dg.ScheduleDefinition(
    name="reconcile_nightly",
    job=reconcile_job,
    cron_schedule="45 1 * * *",
    execution_timezone="Europe/Paris",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)
