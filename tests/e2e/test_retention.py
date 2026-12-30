"""Retention tokenization: raw keeps no plaintext personal data past `retention.raw_pii_days`.

Old screened events lose their identity value (it becomes `hmac:v1:<respondent key>`) and their free text
(it becomes the redacted text); recent events are untouched; the audit row holds counts only; a second run
changes nothing; and the analysis layers are exactly as they were.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from tests.e2e.test_pseudonymization import expected_key
from tests.support.pipeline import (
    REDACTOR,
    SURVEY_ID,
    TEST_HMAC_KEY,
    dbt,
    insert_event,
    load_config,
    privacy_engine,
    rows,
    run_gate,
    send_batch,
)

from privacy.retention import redact_missing, tokenize_old_events

pytestmark = pytest.mark.db

OLD_PANELIST, NEW_PANELIST = "P-FR-900001", "P-FR-900002"
COMMENT = "Call me on 06 12 34 56 78 or write to ana.martin@example.com, thanks"
BASE = {
    "consent": "accepted", "age_band": "35-44", "panel_source": "panel_fr_a",
    "sample_cell": "daily_35_54", "product_code": "384", "overall_liking": "Like moderately",
}  # fmt: skip
AGED_RESPONSES = 40  # every generated response; the crafted `new-pii` one arrives later
LATER = timedelta(days=45)  # retention runs this long after the data was sent


def payload_of(db: Engine, response_id: str) -> dict[str, Any]:
    ((payload,),) = rows(
        db, f"select payload #> '{{data,data}}' from raw.response_event "
        f"where source_response_id = '{response_id}' order by event_id desc limit 1"
    )  # fmt: skip
    return payload  # type: ignore[no-any-return]


@pytest.fixture
def aged(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> dict[str, Any]:
    db = fresh_db
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=71, count=40)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for response_id, panelist in (("old-pii", OLD_PANELIST), ("new-pii", NEW_PANELIST)):
        insert_event(
            db, key=response_id, response_id=response_id, survey_id=SURVEY_ID,
            created_at=stamp, updated_at=stamp,
            answers={**BASE, "panelist_id": panelist, "comment": COMMENT},
        )  # fmt: skip
    dbt(db, tmp_path, "build")  # runs the gate, then the models
    old_ids = [t["source_response_id"] for t in truth] + ["old-pii"]
    with (
        db.begin() as conn
    ):  # `new-pii` arrived 40 days from now: at retention time it is 5 days old
        conn.exec_driver_sql(
            "update raw.response_event set received_at = now() + interval '40 days' "
            "where source_response_id = 'new-pii'"
        )
    return {"db": db, "truth": truth, "old_ids": old_ids, "tmp": tmp_path}


def run_retention(db: Engine):  # type: ignore[no-untyped-def]
    """The job as it would run LATER from now (no data is backdated: that would trip the quarantine rules)."""
    with privacy_engine(db) as engine:
        return tokenize_old_events(engine, TEST_HMAC_KEY, REDACTOR, now=datetime.now(UTC) + LATER)


def test_old_events_are_tokenized_and_recent_ones_are_not(aged: dict[str, Any]) -> None:
    db = aged["db"]
    report = run_retention(db)
    assert report.events_tokenized >= AGED_RESPONSES + 1
    assert report.identity_values >= AGED_RESPONSES + 1

    old = payload_of(db, "old-pii")
    assert old["panelist_id"] == f"hmac:v1:{expected_key(OLD_PANELIST)}"
    assert old["comment"] == "Call me on <PHONE_NUMBER> or write to <EMAIL_ADDRESS>, thanks"
    assert "ana.martin" not in json.dumps(old)
    assert OLD_PANELIST not in json.dumps(old)
    assert old["overall_liking"] == "Like moderately"  # what is not personal is left as received

    new = payload_of(db, "new-pii")  # received just now: still plaintext, still debuggable
    assert new["panelist_id"] == NEW_PANELIST
    assert new["comment"] == COMMENT
    states = dict(rows(db, "select source_response_id, pii_state from raw.response_event"))
    assert states["old-pii"] == "tokenized"
    assert states["new-pii"] == "plaintext"
    assert all(states[r] == "tokenized" for r in aged["old_ids"])
    ((tokenized_at,),) = rows(
        db, "select pii_tokenized_at from raw.response_event where source_response_id = 'old-pii'"
    )
    assert tokenized_at is not None


def test_generated_responses_lose_their_panelist_id(aged: dict[str, Any]) -> None:
    db = aged["db"]
    run_retention(db)
    target = aged["truth"][0]
    payload = payload_of(db, target["source_response_id"])
    assert target["panelist_id"] not in json.dumps(payload)
    assert payload["panelist_id"] == f"hmac:v1:{expected_key(target['panelist_id'])}"
    raw_text = json.dumps(
        rows(db, "select payload from raw.response_event where pii_state = 'tokenized'")
    )
    assert OLD_PANELIST not in raw_text


def test_audit_row_has_counts_and_no_personal_data(aged: dict[str, Any]) -> None:
    db = aged["db"]
    run_retention(db)
    ((action, target, affected),) = rows(
        db,
        "select action_type, target::text, rows_affected::text from audit.privacy_action "
        "where action_type = 'retention_tokenize'",
    )
    assert action == "retention_tokenize"
    assert json.loads(affected)["raw.response_event"] >= AGED_RESPONSES + 1
    for dump in (target, affected):
        assert OLD_PANELIST not in dump
        assert "ana.martin" not in dump
        assert expected_key(OLD_PANELIST) not in dump


def test_a_second_run_changes_nothing(aged: dict[str, Any]) -> None:
    db = aged["db"]
    first = run_retention(db)
    before = rows(
        db, "select event_id, payload::text, pii_tokenized_at from raw.response_event order by 1"
    )
    again = run_retention(db)
    assert first.events_tokenized > 0
    assert again.events_tokenized == 0
    assert (
        rows(
            db,
            "select event_id, payload::text, pii_tokenized_at from raw.response_event order by 1",
        )
        == before
    )
    assert rows(
        db, "select count(*) from audit.privacy_action where action_type = 'retention_tokenize'"
    ) == [(1,)]


def test_the_analysis_layers_are_unchanged_and_the_gate_still_works(aged: dict[str, Any]) -> None:
    db, tmp = aged["db"], aged["tmp"]
    snapshot = {
        "responses": rows(
            db, "select response_key, respondent_key from core.fact_response order by 1"
        ),
        "answers": rows(
            db, "select count(*), coalesce(sum(answer_value_numeric), 0) from core.fact_answer"
        ),
        "texts": rows(db, "select response_key, answer_text from core.fact_answer_text order by 1"),
        "marts": rows(db, "select * from marts.mart_product_scores order by 1, 2"),
    }
    run_retention(db)
    dbt(db, tmp, "build")  # a normal incremental build over tokenized raw
    after = {
        "responses": rows(
            db, "select response_key, respondent_key from core.fact_response order by 1"
        ),
        "answers": rows(
            db, "select count(*), coalesce(sum(answer_value_numeric), 0) from core.fact_answer"
        ),
        "texts": rows(db, "select response_key, answer_text from core.fact_answer_text order by 1"),
        "marts": rows(db, "select * from marts.mart_product_scores order by 1, 2"),
    }
    assert after == snapshot
    assert run_gate(db).purged_total == 0


def test_a_full_refresh_over_tokenized_raw_gives_the_same_core(aged: dict[str, Any]) -> None:
    """Replays work: the models never read the identity field, and comments come from the redaction."""
    db, tmp = aged["db"], aged["tmp"]
    before = rows(db, "select response_key, respondent_key from core.fact_response order by 1")
    texts = rows(db, "select response_key, answer_text from core.fact_answer_text order by 1")
    run_retention(db)
    dbt(db, tmp, "build", "--full-refresh")
    assert (
        rows(db, "select response_key, respondent_key from core.fact_response order by 1") == before
    )
    assert (
        rows(db, "select response_key, answer_text from core.fact_answer_text order by 1") == texts
    )


def test_staging_copies_of_comments_are_cleaned_too(aged: dict[str, Any]) -> None:
    db = aged["db"]
    long_sql = (
        "select count(*) from staging.stg_answers_long "
        "where source_response_id = '{}' and raw_value_text like '%ana.martin%'"
    )
    events_sql = (
        "select count(*) from staging.stg_events "
        "where source_response_id = '{}' and answers::text like '%ana.martin%'"
    )
    assert rows(db, long_sql.format("old-pii")) == [
        (1,)
    ]  # planted, and in staging before retention
    assert rows(db, events_sql.format("old-pii")) == [(1,)]
    run_retention(db)
    assert rows(db, long_sql.format("old-pii")) == [(0,)]
    assert rows(db, events_sql.format("old-pii")) == [(0,)]
    assert rows(db, long_sql.format("new-pii")) == [(1,)]  # a recent event keeps its plaintext


def test_comments_that_passed_before_redaction_existed_are_backfilled(aged: dict[str, Any]) -> None:
    """A deployment that upgrades has screened responses with no redaction row: the nightly job fills them."""
    db, tmp = aged["db"], aged["tmp"]
    before = rows(db, "select response_key, answer_text from core.fact_answer_text order by 1")
    assert before
    with db.begin() as conn:
        conn.exec_driver_sql("delete from privacy.text_redaction")
    dbt(db, tmp, "build")
    assert rows(db, "select count(*) from core.fact_answer_text") == [(0,)]  # gone until redacted
    with privacy_engine(db) as engine:
        filled = redact_missing(engine, REDACTOR)
        assert filled == len(before)
        assert redact_missing(engine, REDACTOR) == 0  # nothing left to do
    dbt(db, tmp, "build")
    assert (
        rows(db, "select response_key, answer_text from core.fact_answer_text order by 1") == before
    )
