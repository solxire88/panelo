"""Dagster: health and alerts every 5 minutes, and an hourly heartbeat to an external dead-man monitor."""

import os
import urllib.request
from datetime import UTC, datetime

import dagster as dg

from orchestration.monitoring import compute_source_health, evaluate_alerts
from orchestration.notify import sender_from_env
from orchestration.warehouse import Warehouse


@dg.asset(key=["meta", "source_health"], group_name="monitoring",
          description="Per survey health snapshot, then alerts opened, re-sent or resolved.")  # fmt: skip
def source_health(warehouse: Warehouse) -> dg.MaterializeResult[None]:
    engine = warehouse.engine()
    now = datetime.now(UTC)
    health = compute_source_health(engine, now)
    counts = evaluate_alerts(engine, health, sender_from_env(), now)
    return dg.MaterializeResult(metadata={"surveys": len(health), **counts})


@dg.asset(key=["monitoring", "heartbeat"], group_name="monitoring",
          description="Ping HEARTBEAT_URL; the external monitor alerts when it stops (brief 9.2).")  # fmt: skip
def heartbeat() -> dg.MaterializeResult[None]:
    url = os.environ.get("HEARTBEAT_URL", "")
    if not url:
        return dg.MaterializeResult(metadata={"sent": False})
    if not url.startswith("https://"):
        raise ValueError("HEARTBEAT_URL must be an https URL")
    urllib.request.urlopen(url, timeout=15).close()  # noqa: S310 (checked to be https)
    return dg.MaterializeResult(metadata={"sent": True})


monitor_job = dg.define_asset_job(name="monitor", selection=dg.AssetSelection.assets(source_health))
heartbeat_job = dg.define_asset_job(
    name="heartbeat_job", selection=dg.AssetSelection.assets(heartbeat)
)
monitor_schedule = dg.ScheduleDefinition(
    name="monitor_5min",
    job=monitor_job,
    cron_schedule="*/5 * * * *",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)
heartbeat_schedule = dg.ScheduleDefinition(
    name="heartbeat_hourly",
    job=heartbeat_job,
    cron_schedule="7 * * * *",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)
