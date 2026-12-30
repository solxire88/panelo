"""Soda contracts on the core tables, run after the dbt models of every transform run."""

import os
from pathlib import Path

import dagster as dg

from orchestration.quality_results import soda_check_rows, write_rows
from orchestration.warehouse import Warehouse


def soda_dir() -> Path:
    configured = os.environ.get("SODA_DIR")
    return (
        Path(configured) if configured else Path(__file__).resolve().parents[4] / "quality" / "soda"
    )


@dg.asset(
    key=["quality", "soda_contracts"],
    deps=[
        dg.AssetKey(["core", "fact_response"]),
        dg.AssetKey(["core", "fact_answer"]),
        dg.AssetKey(["core", "fact_answer_text"]),
        dg.AssetKey(["core", "dim_question"]),
    ],
    group_name="quality",
    description=(
        "Soda contracts on core.fact_response, core.fact_answer and core.fact_answer_text. Results go to "
        "meta.quality_check_result; a failing check is recorded and shown here, it does not fail the run."
    ),
)
def soda_contracts(
    context: dg.AssetExecutionContext, warehouse: Warehouse
) -> dg.MaterializeResult[None]:
    root = soda_dir()
    password = Path(warehouse.password_file).read_text(encoding="utf-8").strip()
    environment = {
        "SODA_PG_HOST": warehouse.host,
        "SODA_PG_PORT": str(warehouse.port),
        "SODA_PG_DATABASE": warehouse.dbname,
        "SODA_PG_USER": warehouse.user,
        "SODA_PG_PASSWORD": password,
    }
    rows = soda_check_rows(root / "contracts", root / "data_source.yml", environment)
    write_rows(warehouse.engine(), context.run.run_id, rows)
    failed = [r for r in rows if r.status in ("fail", "error")]
    for row in failed:  # names only: a check name never holds a value
        context.log.warning(f"soda check {row.status}: {row.check_name}")
    return dg.MaterializeResult(
        metadata={
            "checks": len(rows),
            "checks_failed": len(failed),
            "failed_checks": [r.check_name for r in failed],
        }
    )
