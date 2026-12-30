"""The wide mart of a survey is built from its config alone: one row per response, one column per question."""

from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import (
    TEST_HMAC_KEY,
    dbt,
    load_config,
    privacy_engine,
    rows,
    send_batch,
)

from privacy.erasure import request_erasure, run_erasure

pytestmark = pytest.mark.db

TABLE = "marts.mart_survey__cig_product_test_q1"


def test_wide_mart_has_a_column_per_question_and_erasure_reaches_it(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    load_config(fresh_db)
    truth = send_batch(fresh_db, secrets_dir, tmp_path, seed=51, count=60)
    dbt(fresh_db, tmp_path, "build")

    columns = {
        name
        for (name,) in rows(
            fresh_db,
            "select column_name from information_schema.columns where table_schema = 'marts' "
            "and table_name = 'mart_survey__cig_product_test_q1'",
        )
    }
    assert {"overall_liking", "taste_liking", "strength_jar", "consent", "is_reportable"} <= columns
    assert "improvement_comment" not in columns  # free text never reaches the marts
    assert rows(fresh_db, f"select count(*) from {TABLE}") == rows(
        fresh_db, "select count(*) from core.fact_response"
    )
    assert rows(fresh_db, f"select sum(overall_liking) from {TABLE}") == [
        (sum(line["liking"] or 0 for line in truth),)
    ]
    # the BI role may read it, and only because it is a mart
    assert rows(fresh_db, f"select has_table_privilege('bi_ro', '{TABLE}', 'select')") == [(True,)]
    assert rows(fresh_db, f"select has_table_privilege('transform_rw', '{TABLE}', 'select')") == [
        (True,)
    ]

    target = truth[0]
    key_sql = (
        "select response_key from core.fact_response "
        f"where source_response_id = '{target['source_response_id']}'"
    )
    ((response_key,),) = rows(fresh_db, key_sql)
    with privacy_engine(fresh_db) as engine:
        report = run_erasure(
            engine,
            TEST_HMAC_KEY,
            request_erasure(engine, TEST_HMAC_KEY, target["panelist_id"]),
        )
    assert report.status == "completed"
    assert rows(
        fresh_db, f"select count(*) from {TABLE} where response_key = '{response_key}'"
    ) == [(0,)]
