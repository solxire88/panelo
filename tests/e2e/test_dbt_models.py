"""Tasks 10 and 11: the dbt models against generator ground truth, driven by the loaded survey config.

Synthetic events go in through the real receiver code (signature check and insert as ingest_rw). The
survey config is loaded by the real loader as transform_rw, then `dbt build` runs as transform_rw (an
operator login that SETs ROLE). Counts and numeric values in fact_answer must equal what the generator
says it sent. A second run changes nothing, a second batch is picked up incrementally, a late-arriving
older event never replaces a newer one, and a renamed field, an unknown label and an unknown field are
handled by the config, not by code.
"""

import copy
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
import yaml
from sqlalchemy.engine import Engine
from tests.support.pipeline import (
    CONFIG,
    NUMERIC,
    SURVEY_ID,
    dbt,
    expected_question_counts,
    fact_counts,
    insert_event,
    load_config,
    numeric_distribution,
    rows,
    send_batch,
)

from pipeline_common.config.models import SurveyConfig, parse_survey

pytestmark = pytest.mark.db


def test_models_match_generator_ground_truth(db: Engine, secrets_dir: Path, tmp_path: Path) -> None:
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=7, count=120)
    out = dbt(db, tmp_path, "build")
    assert "ERROR=0" in out
    assert "WARN=0" in out

    # events and responses
    assert rows(db, "select count(*) from staging.stg_events") == [(480,)]
    assert rows(db, "select count(*) from intermediate.int_response_latest") == [(120,)]
    assert rows(
        db, "select min(event_count), max(event_count) from intermediate.int_response_latest"
    ) == [(4, 4)]

    # the done condition of task 10: fact_answer against ground truth, per question
    with_liking = sum(1 for line in truth if line["liking"] is not None)
    assert rows(
        db, "select count(*) from core.fact_answer where question_key = 'overall_liking'"
    ) == [(with_liking,)]
    assert fact_counts(db) == expected_question_counts(truth)

    # task 11: the config turns labels (French and English) into the numeric values the generator sent
    for question_key, field in NUMERIC.items():
        wanted = Counter(line[field] for line in truth if line[field] is not None)
        assert numeric_distribution(db, question_key) == wanted, question_key
    assert rows(
        db,
        "select count(*) from core.fact_answer where parse_status = 'mapped' and answer_value_numeric is null",
    ) == [(0,)]

    # hidden fields are recognised through meta.field_map and are never answers; the identity field
    # (role pii) never reaches staging at all
    assert rows(
        db,
        "select count(*) from core.fact_answer where question_key in ('panelist_id', 'quota_cell')",
    ) == [(0,)]
    assert rows(
        db, "select count(*) from intermediate.int_answers_mapped where field_role = 'hidden'"
    ) == [(120 * 4 * 3,)]  # sample source, product code, quota cell; the panelist id is stripped
    assert rows(
        db, "select count(*) from intermediate.int_answers_mapped where field_role = 'unmapped'"
    ) == [(0,)]

    # the dbt schemas belong to transform_rw, and the BI role cannot read the core layer
    owners = rows(
        db,
        "select distinct tableowner from pg_tables "
        "where schemaname in ('staging', 'intermediate', 'core')",
    )
    assert owners == [("transform_rw",)]
    assert rows(db, "select has_schema_privilege('bi_ro', 'core', 'usage')") == [(False,)]

    # a second run with nothing new changes nothing
    long_rows = rows(db, "select count(*) from staging.stg_answers_long")
    dbt(db, tmp_path, "build")
    assert rows(db, "select count(*) from staging.stg_events") == [(480,)]
    assert rows(db, "select count(*) from staging.stg_answers_long") == long_rows
    assert fact_counts(db) == expected_question_counts(truth)

    # a second batch is picked up by the incremental models
    more = send_batch(db, secrets_dir, tmp_path, seed=8, count=30)
    dbt(db, tmp_path, "build")
    assert rows(db, "select count(*) from staging.stg_events") == [(600,)]
    assert rows(db, "select count(*) from intermediate.int_response_latest") == [(150,)]
    assert fact_counts(db) == expected_question_counts(truth) + expected_question_counts(more)
    assert rows(
        db, "select count(*) - count(distinct answer_event_key) from staging.stg_answers_long"
    ) == [(0,)]


def test_a_late_older_event_never_replaces_a_newer_one(fresh_db: Engine, tmp_path: Path) -> None:
    """The newer event arrives first, the older one afterwards (out of order); the newer still wins."""
    load_config(fresh_db)
    common = {
        "response_id": "late-resp-1",
        "survey_id": SURVEY_ID,
        "created_at": "2026-03-01T10:00:00.000Z",
    }
    # arrives first (earlier received_at) but is the NEWER version of the response
    insert_event(
        fresh_db, key="newer", updated_at="2026-03-01T10:00:09.000Z", **common,
        answers={**SCREENED, "overall_liking": "Like very much"},
    )  # fmt: skip
    # arrives second but is OLDER (a partial)
    insert_event(
        fresh_db, key="older", updated_at="2026-03-01T10:00:02.000Z", **common,
        answers=SCREENED, finished=False, event="responseCreated",
    )  # fmt: skip

    dbt(fresh_db, tmp_path, "build")
    ((latest_type, event_count, is_finished),) = rows(
        fresh_db,
        "select latest_event_type, event_count, is_finished from intermediate.int_response_latest "
        "where source_response_id = 'late-resp-1'",
    )
    assert (latest_type, event_count, is_finished) == ("responseFinished", 2, True)
    answers = {
        key: (text_value, numeric)
        for key, text_value, numeric in rows(
            fresh_db,
            "select a.question_key, a.answer_value_text, a.answer_value_numeric from core.fact_answer a "
            "join intermediate.int_response_latest r using (response_key) "
            "where r.source_response_id = 'late-resp-1'",
        )
    }
    assert answers == {
        "consent": ("accepted", None),
        "age_band": ("35-44", None),
        "overall_liking": ("Like very much", 8),
    }


# what a hand-made response needs: the two screener answers (option labels of the config) and a valid product
SCREENED = {"consent": "accepted", "age_band": "35-44", "product_code": "384"}


def renamed_config() -> SurveyConfig:
    """overall_liking was asked under another field id until 1 February 2026 (a rename in the tool)."""
    raw = copy.deepcopy(yaml.safe_load(CONFIG.read_text(encoding="utf-8")))
    liking = next(q for q in raw["questions"] if q["key"] == "overall_liking")
    liking["source_fields"] = [
        {"id": "q_liking_old", "until": date(2026, 2, 1)},
        {"id": "overall_liking", "from": date(2026, 2, 1)},
    ]
    return parse_survey(raw)


def test_the_config_decides_what_a_field_means(fresh_db: Engine, tmp_path: Path) -> None:
    load_config(fresh_db, renamed_config())
    common = {"survey_id": SURVEY_ID, "finished": True}
    # created before the rename: the old field id carries the liking answer (in French)
    insert_event(
        fresh_db, key="e1", response_id="r-old", created_at="2026-01-20T12:00:00.000Z",
        updated_at="2026-01-20T12:01:00.000Z", answers={**SCREENED, "q_liking_old": "J'aime beaucoup"}, **common,
    )  # fmt: skip
    # created after the rename: the new field id; the old id is now just an unknown field
    insert_event(
        fresh_db, key="e2", response_id="r-new", created_at="2026-02-10T12:00:00.000Z",
        updated_at="2026-02-10T12:01:00.000Z",
        answers={**SCREENED, "overall_liking": "Like slightly", "q_liking_old": "should be ignored"}, **common,
    )  # fmt: skip
    # a label the scale does not know, a field the config does not know, a blank answer
    insert_event(
        fresh_db, key="e3", response_id="r-odd", created_at="2026-02-10T13:00:00.000Z",
        updated_at="2026-02-10T13:01:00.000Z",
        answers={**SCREENED, "overall_liking": "Quite nice, really", "jar_strength": "",
                 "mystery_field": "x", "purchase_intent": "Probably would buy"},
        **common,
    )  # fmt: skip
    # a survey no config knows: the gate cannot screen it, so it stays pending and dbt never sees it
    insert_event(
        fresh_db, key="e4", response_id="r-foreign", created_at="2026-02-10T14:00:00.000Z",
        updated_at="2026-02-10T14:01:00.000Z", answers={"overall_liking": "Like slightly"},
        survey_id="some-other-survey", finished=True,
    )  # fmt: skip

    dbt(fresh_db, tmp_path, "build")

    facts = {
        (response, key): numeric
        for response, key, numeric in rows(
            fresh_db,
            "select r.source_response_id, a.question_key, a.answer_value_numeric "
            "from core.fact_answer a join intermediate.int_response_latest r using (response_key)",
        )
    }
    # both eras land on the same question, French and English alike, via the dated field map
    assert facts[("r-old", "overall_liking")] == 8
    assert facts[("r-new", "overall_liking")] == 6
    # the unknown label, the blank answer, the unknown field and the unknown survey are not facts
    assert ("r-odd", "overall_liking") not in facts
    assert ("r-odd", "strength_jar") not in facts
    assert facts[("r-odd", "purchase_intent")] == 4
    assert not any(response == "r-foreign" for response, _ in facts)

    statuses = {
        (response, field): (role, status)
        for response, field, role, status in rows(
            fresh_db,
            "select source_response_id, source_field_id, field_role, parse_status "
            "from intermediate.int_answers_mapped",
        )
    }
    assert statuses[("r-odd", "overall_liking")] == ("answer", "unmapped_label")
    assert statuses[("r-odd", "jar_strength")] == ("answer", "empty")
    assert statuses[("r-odd", "mystery_field")] == ("unmapped", "unmapped")
    assert statuses[("r-new", "q_liking_old")] == ("unmapped", "unmapped")
    assert not any(
        response == "r-foreign" for response, _ in statuses
    )  # never screened, never staged
    assert rows(
        fresh_db,
        "select screen_state from raw.response_event where source_response_id = 'r-foreign'",
    ) == [("pending",)]
    assert statuses[("r-old", "q_liking_old")] == ("answer", "mapped")
