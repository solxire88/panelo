"""SC8: a question renamed mid-field keeps one continuous series, and every answer joins the wording version
that was valid on its local submission date.

The generator's "rename" scenario spans 2026-01-20 to 2026-02-09: the taste question's field is renamed on
1 February and an aftertaste just-about-right question appears on 25 January.
"""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import dbt, load_config, rows, send_batch

pytestmark = pytest.mark.db


def test_rename_scenario_has_no_gap(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> None:
    load_config(fresh_db)
    truth = send_batch(
        fresh_db,
        secrets_dir,
        tmp_path,
        seed=31,
        count=210,
        defects=frozenset({"quality"}),
        start="2026-01-20T12:00:00+01:00",
        span_days=21,
        scenarios=frozenset({"rename"}),
    )
    dbt(fresh_db, tmp_path, "build")

    # taste liking has answers on every field day, on both sides of the rename
    days = rows(
        fresh_db,
        "select distinct submitted_date from core.fact_answer where question_key = 'taste_liking' order by 1",
    )
    found = [d for (d,) in days]
    assert (found[-1] - found[0]).days + 1 == len(found)
    assert found[0] < date(2026, 2, 1) < found[-1]
    assert rows(
        fresh_db, "select count(*) from core.fact_answer where question_key = 'taste_liking'"
    ) == [(sum(1 for line in truth if "taste" in line["attributes"]),)]
    assert rows(
        fresh_db,
        "select count(*) from intermediate.int_answers_mapped where field_role = 'unmapped'",
    ) == [(0,)]

    # two wording versions, and each answer joined the one valid on its date
    assert rows(
        fresh_db,
        "select version_no, valid_from, is_current from core.dim_question "
        "where question_key = 'taste_liking' order by 1",
    ) == [(1, date(2026, 1, 1), False), (2, date(2026, 2, 1), True)]
    assert rows(
        fresh_db,
        "select count(*) from core.fact_answer a join core.dim_question d using (question_version_key) "
        "where a.submitted_date < d.valid_from or a.submitted_date >= d.valid_to",
    ) == [(0,)]

    # the added question has answers only from the day it appeared
    first, count = rows(
        fresh_db,
        "select min(submitted_date), count(*) from core.fact_answer where question_key = 'aftertaste_jar'",
    )[0]
    assert first >= date(2026, 1, 25)
    assert count == sum(1 for line in truth if line["aftertaste_jar"] is not None)
