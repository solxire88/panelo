"""SC10: erase one respondent from every layer, and a re-sent webhook for them is suppressed.

Real Postgres, the real receiver code, the real gate and erasure as privacy_admin, dbt as transform_rw.
"""

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from tests.e2e.test_pseudonymization import expected_key
from tests.support.pipeline import (
    SURVEY_ID,
    TEST_HMAC_HEX,
    TEST_HMAC_KEY,
    dbt,
    insert_event,
    load_config,
    privacy_engine,
    rows,
    run_gate,
    send_batch,
)

from privacy import erasure
from privacy.erasure import (
    ErasureError,
    request_erasure,
    run_erasure,
    run_pending_erasures,
    verify_request,
)
from privacy.gate import GATE_LOCK
from privacy.pseudonym import HmacKey, KeyProblem

pytestmark = pytest.mark.db


def footprint(db: Engine, panelist_id: str, response_id: str) -> dict[str, int]:
    """Rows about one person in every table that can hold them."""
    key = expected_key(panelist_id)
    queries = {
        "raw": f"select count(*) from raw.response_event where source_response_id = '{response_id}'",
        "pseudonyms": f"select count(*) from privacy.event_respondent where respondent_key = '{key}'",
        "stg_events": f"select count(*) from staging.stg_events where source_response_id = '{response_id}'",
        "stg_answers": f"select count(*) from staging.stg_answers_long where source_response_id = '{response_id}'",
        "int_latest": f"select count(*) from intermediate.int_response_latest where source_response_id = '{response_id}'",
        "int_answers": f"select count(*) from intermediate.int_answers_mapped where source_response_id = '{response_id}'",
        "fact_response": f"select count(*) from core.fact_response where source_response_id = '{response_id}'",
        "dim_respondent": f"select count(*) from core.dim_respondent where respondent_key = '{key}'",
        "text_redaction": f"select count(*) from privacy.text_redaction where source_response_id = '{response_id}'",
        "fact_answer_text": (
            "select count(*) from core.fact_answer_text t join core.fact_response r using (response_key) "
            f"where r.source_response_id = '{response_id}'"
        ),
    }
    return {name: int(rows(db, sql)[0][0]) for name, sql in queries.items()}


def mart_total(db: Engine) -> tuple[int, int]:
    n, total = rows(
        db,
        "select coalesce(sum(n_liking), 0), coalesce(sum(liking_sum), 0) from marts.mart_product_scores",
    )[0]
    return int(n), int(total)


@pytest.fixture
def built(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> dict[str, Any]:
    load_config(fresh_db)
    truth = send_batch(fresh_db, secrets_dir, tmp_path, seed=41, count=80)
    dbt(fresh_db, tmp_path, "build")
    target = next(line for line in truth if line["liking"] is not None and line["has_comment"])
    return {
        "db": fresh_db,
        "truth": truth,
        "target": target,
        "tmp": tmp_path,
        "secrets": secrets_dir,
    }


def test_sc10_the_person_is_in_no_table_afterwards_and_nobody_else_is_touched(
    built: dict[str, Any],
) -> None:
    db, truth, target, tmp = built["db"], built["truth"], built["target"], built["tmp"]
    person, response = target["panelist_id"], target["source_response_id"]
    before = footprint(db, person, response)
    assert all(n > 0 for n in before.values()), before
    marts_before = mart_total(db)
    others_raw = rows(db, "select count(*) from raw.response_event")[0][0] - before["raw"]

    # intake stores the HMAC of the identifier and nothing else
    now = datetime.now(UTC)
    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, f"  {person.lower()} ", now=now)
        ((hmac_value, status, due),) = rows(
            db,
            f"select identifier_hmac, status, due_at from privacy.erasure_request where request_id = '{request_id}'",
        )
        assert hmac_value == expected_key(person)
        assert status == "received"
        assert due == now + timedelta(days=30)
        assert person not in str(rows(db, "select * from privacy.erasure_request"))

        report = run_erasure(engine, TEST_HMAC_KEY, request_id, now=now)
    assert report.status == "completed"
    assert report.responses == 1
    assert report.deleted["raw.response_event"] == 4

    # the person is gone from every layer; everyone else is exactly where they were
    assert set(footprint(db, person, response).values()) == {0}
    assert rows(db, "select count(*) from raw.response_event") == [(others_raw,)]
    assert rows(db, "select count(*) from core.fact_response") == [(len(truth) - 1,)]

    # recorded: suppression, request outcome, and an audit row that names nobody
    assert rows(db, "select identifier_hmac, request_id::text from privacy.suppression") == [
        (hmac_value, request_id)
    ]
    ((status, affected, completed, verified),) = rows(
        db,
        f"select status, rows_affected::text, completed_at is not null, verified_at is not null "
        f"from privacy.erasure_request where request_id = '{request_id}'",
    )
    assert (status, completed, verified) == ("completed", True, False)
    audit = rows(
        db,
        "select action_type, target::text, rows_affected::text from audit.privacy_action where action_type = 'erasure'",
    )
    assert len(audit) == 1
    for dump in (audit[0][1], audit[0][2], affected):
        assert person not in dump
        assert response not in dump
        assert hmac_value not in dump

    # the marts are aggregates: they still hold the person until the next run rebuilds them,
    # so the second verification has to wait for that run
    assert mart_total(db) == marts_before
    with privacy_engine(db) as engine:
        assert verify_request(engine, request_id) is False
        assert rows(
            db, f"select verified_at from privacy.erasure_request where request_id = '{request_id}'"
        ) == [(None,)]
        dbt(db, tmp, "build")  # the next transform run
        assert mart_total(db) == (marts_before[0] - 1, marts_before[1] - round(target["liking"]))
        assert verify_request(engine, request_id) is True
    assert rows(
        db,
        f"select verified_at is not null from privacy.erasure_request where request_id = '{request_id}'",
    ) == [(True,)]
    assert set(footprint(db, person, response).values()) == {0}

    # running the same request again changes nothing
    with privacy_engine(db) as engine:
        again = run_erasure(engine, TEST_HMAC_KEY, request_id)
    assert again.status == "completed"
    assert rows(db, "select count(*) from audit.privacy_action where action_type = 'erasure'") == [
        (1,)
    ]


def test_sc10_a_webhook_re_sent_for_the_erased_person_is_suppressed(built: dict[str, Any]) -> None:
    db, truth, target, tmp = built["db"], built["truth"], built["target"], built["tmp"]
    person, response = target["panelist_id"], target["source_response_id"]
    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, person)
        run_erasure(engine, TEST_HMAC_KEY, request_id)
    counts_before = rows(db, "select coalesce(sum(responses), 0) from meta.purged_response_count")

    # the survey tool re-sends everything (same seed = same payloads): the other events are duplicates,
    # the erased person's events are new to raw again
    send_batch(db, built["secrets"], tmp, seed=41, count=80)
    assert footprint(db, person, response)["raw"] == 4

    report = run_gate(db)
    assert report.suppressed == 1
    assert report.passed == 0  # everyone else was already screened
    assert footprint(db, person, response)["raw"] == 0
    assert footprint(db, person, response)["pseudonyms"] == 0
    assert (
        rows(db, "select coalesce(sum(responses), 0) from meta.purged_response_count")
        == counts_before
    )  # not a purge
    ((target_json,),) = rows(
        db, "select target::text from audit.privacy_action where action_type = 'screen_purge'"
    )
    assert json.loads(target_json)["responses_suppressed"] == 1
    assert person not in target_json

    dbt(db, tmp, "build")
    assert set(footprint(db, person, response).values()) == {0}
    assert rows(db, "select count(*) from core.fact_response") == [(len(truth) - 1,)]


def test_a_person_whose_events_are_still_waiting_to_be_screened_is_erased_too(
    fresh_db: Engine,
) -> None:
    db = fresh_db
    load_config(db)
    insert_event(
        db, key="w1", response_id="waiting-1", survey_id=SURVEY_ID,
        created_at="2026-03-01T10:00:00.000Z", updated_at="2026-03-01T10:01:00.000Z",
        answers={"consent": "accepted", "panelist_id": "P-FR-000777"}, event="responseCreated", finished=False,
    )  # fmt: skip
    run_gate(db)  # no age answer yet: stays pending, so it has no pseudonym
    assert rows(db, "select screen_state from raw.response_event") == [("pending",)]
    assert rows(db, "select count(*) from privacy.event_respondent") == [(0,)]

    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, "P-FR-000777")
        report = run_erasure(engine, TEST_HMAC_KEY, request_id)
    assert report.status == "completed"
    assert report.deleted["raw.response_event"] == 1
    assert rows(db, "select count(*) from raw.response_event") == [(0,)]


def test_an_unknown_identifier_is_no_match_but_is_still_suppressed(fresh_db: Engine) -> None:
    db = fresh_db
    load_config(db)
    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, "P-FR-424242")
        report = run_erasure(engine, TEST_HMAC_KEY, request_id)
    assert report.status == "no_match"
    assert rows(
        db,
        f"select status, verified_at is not null from privacy.erasure_request where request_id = '{request_id}'",
    ) == [("no_match", True)]
    # the person may sign up later: their first response is suppressed too
    insert_event(
        db, key="s1", response_id="later-1", survey_id=SURVEY_ID,
        created_at="2026-03-01T10:00:00.000Z", updated_at="2026-03-01T10:01:00.000Z",
        answers={"consent": "accepted", "age_band": "35-44", "panelist_id": "P-FR-424242"}, event="responseCreated",
    )  # fmt: skip
    assert run_gate(db).suppressed == 1
    assert rows(db, "select count(*) from raw.response_event") == [(0,)]


def test_a_failed_verification_rolls_everything_back_and_marks_the_request(
    built: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, target = built["db"], built["target"]
    person, response = target["panelist_id"], target["source_response_id"]
    before = footprint(db, person, response)
    monkeypatch.setattr(erasure, "_remaining", lambda *args, **kwargs: {"core.fact_response": 1})

    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, person)
        with pytest.raises(ErasureError, match="verification failed"):
            run_erasure(engine, TEST_HMAC_KEY, request_id)
    assert footprint(db, person, response) == before  # nothing was deleted
    assert rows(db, "select count(*) from privacy.suppression") == [(0,)]
    assert rows(db, "select count(*) from audit.privacy_action where action_type = 'erasure'") == [
        (0,)
    ]
    assert rows(
        db, f"select status from privacy.erasure_request where request_id = '{request_id}'"
    ) == [("failed",)]


def test_a_different_key_is_refused_and_the_request_stays_open(built: dict[str, Any]) -> None:
    db, target = built["db"], built["target"]
    with privacy_engine(db) as engine:
        request_id = request_erasure(engine, TEST_HMAC_KEY, target["panelist_id"])
        wrong = HmacKey(version=1, secret=bytes.fromhex("cd" * 32))
        with pytest.raises(KeyProblem):
            run_erasure(engine, wrong, request_id)
    assert rows(
        db, f"select status from privacy.erasure_request where request_id = '{request_id}'"
    ) == [("received",)]
    assert footprint(db, target["panelist_id"], target["source_response_id"])["raw"] == 4


def test_pending_requests_are_run_in_order_and_each_is_recorded(built: dict[str, Any]) -> None:
    db, truth = built["db"], built["truth"]
    people = [line for line in truth if line["liking"] is not None][:3]
    with privacy_engine(db) as engine:
        ids = [request_erasure(engine, TEST_HMAC_KEY, p["panelist_id"]) for p in people]
        reports = run_pending_erasures(engine, TEST_HMAC_KEY)
        assert [r.request_id for r in reports] == ids
        assert {r.status for r in reports} == {"completed"}
        assert run_pending_erasures(engine, TEST_HMAC_KEY) == []
    assert rows(db, "select count(*) from privacy.suppression") == [(3,)]
    assert rows(db, "select count(*) from core.fact_response") == [(len(truth) - 3,)]


def test_only_privacy_admin_can_read_or_write_erasure_data(fresh_db: Engine) -> None:
    db = fresh_db
    for role in ("transform_rw", "ingest_rw", "bi_ro"):
        for statement in (
            "select * from privacy.erasure_request",
            "select * from privacy.suppression",
            "insert into privacy.suppression (identifier_hmac, key_version) values ('x', 1)",
        ):
            with db.connect() as conn:
                conn.exec_driver_sql(f"set role {role}")
                with pytest.raises(DBAPIError) as error:
                    conn.exec_driver_sql(statement)
                assert error.value.orig.pgcode == "42501"  # type: ignore[union-attr]
                conn.rollback()


def test_an_erasure_waits_for_a_screening_in_progress(fresh_db: Engine) -> None:
    """They share one lock, so an erasure never interleaves with the gate."""
    db = fresh_db
    load_config(db)
    done = threading.Event()

    def erase() -> None:
        with privacy_engine(db) as engine:
            request_id = request_erasure(engine, TEST_HMAC_KEY, "P-FR-000001")
            run_erasure(engine, TEST_HMAC_KEY, request_id)
        done.set()

    holder = create_engine(db.url).connect()
    try:
        holder.execute(text("select pg_advisory_lock(:k)"), {"k": GATE_LOCK})
        worker = threading.Thread(target=erase)
        worker.start()
        time.sleep(1.0)
        assert not done.is_set()  # blocked on the lock the gate holds
        holder.execute(text("select pg_advisory_unlock(:k)"), {"k": GATE_LOCK})
        worker.join(timeout=20)
        assert done.is_set()
    finally:
        holder.close()


def test_the_test_key_is_the_one_the_expected_hash_uses() -> None:
    assert TEST_HMAC_KEY.secret == bytes.fromhex(TEST_HMAC_HEX)
