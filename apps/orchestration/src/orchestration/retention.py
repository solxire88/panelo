"""The nightly retention job: tokenize raw personal data older than the survey's `raw_pii_days`.

Same queue tag as the transform and the erasure, so it never overlaps either (one `queue=transform`
run at a time), and the same database lock as the gate.
"""

import os

import dagster as dg

from orchestration.warehouse import Warehouse
from privacy.pseudonym import load_hmac_key
from privacy.redact import Redactor
from privacy.retention import redact_missing, tokenize_old_events


@dg.asset(
    key=["privacy", "retention_tokenize"],
    group_name="privacy",
    description=(
        "Replaces identity values in raw payloads with keyed tokens and free text with its redacted "
        "version, once an event is older than the survey's raw_pii_days."
    ),
)
def retention_tokenize(
    context: dg.AssetExecutionContext, privacy_warehouse: Warehouse
) -> dg.MaterializeResult[None]:
    key = load_hmac_key(os.environ.get("HMAC_KEY_FILE", "/run/secrets/hmac_key_v1"))
    redactor = Redactor()
    backfilled = redact_missing(privacy_warehouse.engine(), redactor, run_id=context.run.run_id)
    report = tokenize_old_events(
        privacy_warehouse.engine(), key, redactor, run_id=context.run.run_id
    )
    return dg.MaterializeResult(  # counts only
        metadata={
            "texts_backfilled": backfilled,
            "events_tokenized": report.events_tokenized,
            "identity_values": report.identity_values,
            "texts_replaced": report.texts_replaced,
            "events_skipped_no_config": report.skipped_no_config,
        }
    )


retention_job = dg.define_asset_job(
    name="retention",
    selection=dg.AssetSelection.assets(retention_tokenize),
    tags={"queue": "transform"},
    description="Tokenize raw personal data older than the retention threshold.",
)

retention_schedule = dg.ScheduleDefinition(
    name="retention_nightly",
    job=retention_job,
    cron_schedule="30 2 * * *",
    execution_timezone="Europe/Paris",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)
