"""Reading dbt's run_results.json into check rows (no database)."""

import json
from pathlib import Path

from orchestration.quality_results import CheckRow, dbt_check_rows


def write(target: Path, results: list[dict], nodes: dict) -> None:
    target.mkdir()
    (target / "run_results.json").write_text(json.dumps({"results": results}), encoding="utf-8")
    (target / "manifest.json").write_text(json.dumps({"nodes": nodes}), encoding="utf-8")


def test_tests_become_rows_and_models_are_skipped(tmp_path: Path) -> None:
    write(
        tmp_path / "t",
        [
            {"unique_id": "model.p.fact_response", "status": "success", "failures": None},
            {
                "unique_id": "test.p.unique_fact_response_response_key.abc",
                "status": "pass",
                "failures": 0,
            },
            {
                "unique_id": "test.p.not_null_fact_answer_answer_key.def",
                "status": "fail",
                "failures": 3,
            },
            {"unique_id": "test.p.accepted_values_x.ghi", "status": "warn", "failures": 2},
            {"unique_id": "test.p.relationships_y.jkl", "status": "error", "failures": None},
        ],
        {
            "test.p.unique_fact_response_response_key.abc": {
                "name": "unique_fact_response_response_key",
                "attached_node": "model.p.fact_response",
                "config": {"severity": "ERROR"},
            },
            "test.p.not_null_fact_answer_answer_key.def": {
                "name": "not_null_fact_answer_answer_key",
                "attached_node": "model.p.fact_answer",
                "config": {"severity": "ERROR"},
            },
            "test.p.accepted_values_x.ghi": {
                "name": "accepted_values_x",
                "depends_on": {"nodes": ["model.p.int_response_latest"]},
                "config": {"severity": "WARN"},
            },
            "test.p.relationships_y.jkl": {"name": "relationships_y", "config": {}},
        },
    )
    assert dbt_check_rows(tmp_path / "t") == [
        CheckRow("dbt", "unique_fact_response_response_key", "fact_response", "error", "pass", 0),
        CheckRow("dbt", "not_null_fact_answer_answer_key", "fact_answer", "error", "fail", 3),
        CheckRow("dbt", "accepted_values_x", "int_response_latest", "warn", "fail", 2),
        CheckRow("dbt", "relationships_y", "", "error", "error", None),
    ]


def test_no_results_file_gives_no_rows(tmp_path: Path) -> None:
    assert dbt_check_rows(tmp_path) == []
