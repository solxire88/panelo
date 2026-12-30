"""The age and consent gate as the first step of every transform run.

It is the asset behind `raw/response_event`, so dbt's lineage depends on it: no staging model runs
before the gate has screened what is new. It runs as privacy_admin, the only role that may delete
raw events. Only counts reach Dagster's metadata.
"""

import os

import dagster as dg

from orchestration.warehouse import Warehouse
from privacy.gate import screen
from privacy.pseudonym import HmacKey, KeyProblem, load_hmac_key
from privacy.redact import Redactor


@dg.asset(
    key=["raw", "response_event"],
    group_name="raw",
    description=(
        "Age and consent gate (screen_and_pseudonymize): marks new events passed or deletes the "
        "responses of minors and of people who refused consent, before any transform reads them."
    ),
)
def screen_and_pseudonymize(
    context: dg.AssetExecutionContext, privacy_warehouse: Warehouse
) -> dg.MaterializeResult[None]:
    key: HmacKey | None
    try:
        key = load_hmac_key(os.environ.get("HMAC_KEY_FILE", "/run/secrets/hmac_key_v1"))
    except KeyProblem as problem:
        key = None
        context.log.error(f"pseudonymization key unavailable: {problem}")
    report = screen(privacy_warehouse.engine(), key, run_id=context.run.run_id, redactor=Redactor())
    if key is None:
        # what had to be deleted was deleted, nothing was passed; fail the run so it is seen and fixed
        raise RuntimeError(
            f"the pseudonymization key is unavailable: {report.blocked_without_key} response(s) "
            "were held back and nothing was passed"
        )
    return dg.MaterializeResult(
        metadata={
            "responses_passed": report.passed,
            "responses_not_regulated": report.not_regulated,
            "responses_pending": report.pending,
            "events_pseudonymized": report.pseudonymized,
            "responses_purged": report.purged_total,
            "raw_events_deleted": report.raw_events_deleted,
            "staging_rows_deleted": report.staging_rows_deleted,
            "texts_redacted": report.texts_redacted,
            "redacted_entities": dict(report.redacted_entities),
        }
    )
