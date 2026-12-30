"""A CSV upload reaches the marts through the real receiver (as ingest_rw), gate and dbt."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from tests.support.pipeline import ROOT, dbt, load_config, rows

from pipeline_common.config.models import load_survey_file, parse_survey
from receiver.app import create_app
from receiver.settings import Settings
from receiver.store import PostgresStore

pytestmark = pytest.mark.db


def test_csv_to_fact(fresh_db: Engine, tmp_path: Path) -> None:
    raw = load_survey_file(ROOT / "config" / "examples" / "limesurvey_ihut.yml").model_dump(
        by_alias=True, mode="json", exclude_none=True
    )
    raw["source"] = {
        "system": "file",
        "instance": "file_main",
        "survey_ids": ["ihut_csv"],
        "ingest": "upload",
    }
    raw["survey_key"] = "coffee_csv"
    for question in raw["questions"]:
        question["labels"] = [
            {"from": "2026-01-01", **label["texts"]} for label in question["labels"]
        ]
    load_config(fresh_db, parse_survey(raw))

    password = tmp_path / "pw"
    password.write_text(fresh_db.url.password or "")
    settings = Settings(
        sources={"file_main": "file"}, db_host=fresh_db.url.host or "127.0.0.1",
        db_port=fresh_db.url.port or 5432, db_name=fresh_db.url.database or "",
        db_user=fresh_db.url.username or "postgres", db_password_file=password,
        sources_dir=tmp_path / "none",
    )  # fmt: skip
    client = TestClient(create_app(settings, PostgresStore(settings, set_role="ingest_rw")))
    body = (
        "response_id,submitted_at,CONSENT,AGE,LIKING,PID,PROD\n"
        "1,2026-03-02T10:00:00Z,Yes,18 or older,Like very much,c-1,A12\n"
        "2,2026-03-02T10:05:00Z,Yes,Under 18,Like very much,c-2,A12\n"
    )
    response = client.post(
        "/upload/file_main?survey_id=ihut_csv&filename=x.csv",
        content=body.encode(),
        headers={"content-type": "text/csv"},
    )
    assert response.status_code == 202, response.text
    assert response.json() == {"rows": 2, "inserted": 2, "skipped": 0}
    dbt(fresh_db, tmp_path, "build")
    assert rows(
        fresh_db,
        "select answer_value_numeric from core.fact_answer where question_key = 'overall_liking'",
    ) == [(8,)]
    assert rows(fresh_db, "select count(*) from raw.response_event") == [(1,)]  # the minor is gone
    assert rows(fresh_db, "select status, rows_received, rows_inserted from raw.ingest_batch") == [
        ("succeeded", 2, 2)
    ]
