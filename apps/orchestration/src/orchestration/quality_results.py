"""Data quality results: dbt tests and Soda contracts, both written to meta.quality_check_result.

dbt: after every `dbt build` (also a failed one) `run_results.json` is read and one row per test is stored.
Soda: contracts under quality/soda/contracts run against the core tables, one row per check. A Soda failure
is recorded and shown in the run's metadata but does not fail the run (the data is already built); the alert
rule on this table is a later phase.

Rows hold check and object names and failure counts. Never a value from a table.
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

# Soda reports usage to its own collector unless told not to; this project never sends anything out.
os.environ["SODA_CORE_TELEMETRY_ENABLED"] = "false"

STATUS = {"pass": "pass", "success": "pass", "fail": "fail", "warn": "fail", "error": "error"}


@dataclass(frozen=True)
class CheckRow:
    tool: str
    check_name: str
    object_name: str
    severity: str
    status: str
    failures: int | None


def dbt_check_rows(target: Path) -> list[CheckRow]:
    """One row per dbt test in target/run_results.json, severity from the manifest."""
    results_file, manifest_file = target / "run_results.json", target / "manifest.json"
    if not results_file.exists() or not manifest_file.exists():
        return []
    results = json.loads(results_file.read_text(encoding="utf-8"))["results"]
    nodes = json.loads(manifest_file.read_text(encoding="utf-8"))["nodes"]
    rows: list[CheckRow] = []
    for result in results:
        unique_id = result["unique_id"]
        if not unique_id.startswith("test."):
            continue
        node = nodes.get(unique_id, {})
        severity = str(node.get("config", {}).get("severity", "error")).lower()
        status = STATUS.get(result["status"], "skipped")
        if result["status"] == "warn":
            severity = "warn"
        attached = node.get("attached_node") or next(
            iter(node.get("depends_on", {}).get("nodes", [])), ""
        )
        failures = result.get("failures")
        rows.append(
            CheckRow(
                "dbt",
                node.get("name", unique_id),
                attached.rsplit(".", 1)[-1] if attached else "",
                "warn" if severity == "warn" else "error",
                status,
                int(failures) if isinstance(failures, int) else None,
            )
        )
    return rows


def soda_check_rows(
    contracts_dir: Path, data_source: Path, environment: Mapping[str, str]
) -> list[CheckRow]:
    """Run every contract in the directory; a contract that cannot run is one `error` row."""
    from soda_core.contracts import verify_contract_locally

    rows: list[CheckRow] = []
    previous = {name: os.environ.get(name) for name in environment}
    os.environ.update(environment)
    try:
        for contract in sorted(contracts_dir.glob("*.yml")):
            dataset = contract.stem
            try:
                session = verify_contract_locally(
                    data_source_file_path=str(data_source),
                    contract_file_path=str(contract),
                    variables={"database": environment["SODA_PG_DATABASE"]},
                    publish=False,
                )
            except Exception as problem:
                rows.append(
                    CheckRow("soda", f"{dataset}: could not run", dataset, "error", "error", None)
                )
                del problem  # the message may quote data; it is not stored
                continue
            for verification in session.contract_verification_results:
                for result in verification.check_results:
                    rows.append(_soda_row(dataset, result))
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return rows


def _soda_row(dataset: str, result: Any) -> CheckRow:
    check = result.check
    column = getattr(check, "column_name", None)
    name = f"{dataset}.{column}: {check.name}" if column else f"{dataset}: {check.name}"
    metrics = result.diagnostic_metric_values or {}
    failures = next(
        (int(v) for k, v in metrics.items() if k.endswith("_count") and k != "check_rows_tested"),
        None,
    )
    if result.is_passed:
        status = "pass"
    elif result.is_not_evaluated or result.is_excluded:
        status = "skipped"
    else:
        status = "fail"
    return CheckRow(
        "soda", name, dataset, "warn" if result.is_warned else "error", status, failures
    )


def write_rows(
    engine: Engine, run_id: str, rows: list[CheckRow], executed_at: datetime | None = None
) -> None:
    if not rows:
        return
    when = executed_at or datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                insert into meta.quality_check_result
                  (run_id, tool, check_name, object_name, severity, status, failures, executed_at)
                values (:run, :tool, :name, :object, :severity, :status, :failures, :at)
                on conflict (run_id, tool, check_name) do update
                  set status = excluded.status, failures = excluded.failures,
                      severity = excluded.severity, executed_at = excluded.executed_at
                """
            ),
            [
                {
                    "run": run_id,
                    "tool": r.tool,
                    "name": r.check_name,
                    "object": r.object_name,
                    "severity": r.severity,
                    "status": r.status,
                    "failures": r.failures,
                    "at": when,
                }
                for r in rows
            ],
        )
