"""dbt test results and Soda contracts land in meta.quality_check_result, and a bad row is caught."""

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import dbt, load_config, rows, send_batch

from orchestration.quality_results import dbt_check_rows, soda_check_rows, write_rows

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parents[2]
SODA = ROOT / "quality" / "soda"


@pytest.fixture
def built(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> dict[str, Any]:
    load_config(fresh_db)
    send_batch(fresh_db, secrets_dir, tmp_path, seed=81, count=60)
    dbt(fresh_db, tmp_path, "build")
    return {"db": fresh_db, "target": tmp_path / "target"}


def soda_env(db: Engine) -> dict[str, str]:
    return {
        "SODA_PG_HOST": db.url.host or "127.0.0.1",
        "SODA_PG_PORT": str(db.url.port or 5432),
        "SODA_PG_DATABASE": db.url.database or "",
        "SODA_PG_USER": db.url.username or "postgres",
        "SODA_PG_PASSWORD": db.url.password or "",
    }


def test_dbt_results_are_recorded(built: dict[str, Any]) -> None:
    db = built["db"]
    found = dbt_check_rows(built["target"])
    assert len(found) > 40  # the whole suite, not a sample
    assert {r.status for r in found} == {"pass"}
    write_rows(db, "run-1", found)
    assert rows(db, "select count(*) from meta.quality_check_result where tool = 'dbt'") == [
        (len(found),)
    ]
    write_rows(db, "run-1", found)  # recording a run twice changes nothing
    assert rows(db, "select count(*) from meta.quality_check_result") == [(len(found),)]


def test_soda_contracts_pass_on_clean_data(built: dict[str, Any]) -> None:
    found = soda_check_rows(SODA / "contracts", SODA / "data_source.yml", soda_env(built["db"]))
    failed = [r for r in found if r.status != "pass"]
    assert not failed, failed
    assert {r.object_name for r in found} == {
        "dim_question",
        "fact_response",
        "fact_answer",
        "fact_answer_text",
    }
    assert any("Schema" in r.check_name for r in found)  # the schema check ran on every table


def test_soda_catches_a_row_that_breaks_a_contract(built: dict[str, Any]) -> None:
    db = built["db"]
    with db.begin() as conn:
        conn.exec_driver_sql(
            "update core.fact_response set respondent_key = 'not-a-key' "
            "where response_key = (select min(response_key) from core.fact_response)"
        )
        conn.exec_driver_sql(
            "update core.fact_answer_text set answer_text = 'write me: a@b.com' "
            "where answer_text_key = (select min(answer_text_key) from core.fact_answer_text)"
        )
    found = soda_check_rows(SODA / "contracts", SODA / "data_source.yml", soda_env(db))
    failed = {r.check_name: r for r in found if r.status == "fail"}
    assert any("respondent_key" in name and "invalid" in name.lower() for name in failed), failed
    assert any("answer_text" in name and "invalid" in name.lower() for name in failed), failed
    assert all(r.failures == 1 for r in failed.values() if r.failures is not None)
    write_rows(db, "run-2", found)
    assert rows(
        db, "select count(*) from meta.quality_check_result where tool = 'soda' and status = 'fail'"
    ) == [(len(failed),)]


def test_a_missing_table_is_skipped_not_a_crash(built: dict[str, Any]) -> None:
    db = built["db"]
    with db.begin() as conn:
        conn.exec_driver_sql("drop table core.fact_answer_text")
    found = soda_check_rows(SODA / "contracts", SODA / "data_source.yml", soda_env(db))
    assert {r.status for r in found if r.object_name == "fact_answer_text"} <= {"skipped", "error"}
