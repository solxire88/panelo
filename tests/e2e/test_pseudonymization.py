"""Pseudonymization (the second half of screen_and_pseudonymize): every screened event gets a keyed hash of
its identity; the identifier itself never reaches an analysis table; the gate fails closed without the key."""

import hashlib
import hmac
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from tests.support.pipeline import (
    SURVEY_ID,
    TEST_HMAC_HEX,
    TEST_HMAC_KEY,
    dbt,
    insert_event,
    load_config,
    rows,
    run_gate,
    send_batch,
)

from privacy.gate import screen
from privacy.pseudonym import HmacKey, KeyProblem

pytestmark = pytest.mark.db

ADULT = {"consent": "accepted", "age_band": "35-44"}
PANELIST = r"P-(FR|BE)-[0-9]{6}"


def expected_key(panelist_id: str) -> str:
    message = b"respondent:" + panelist_id.strip().lower().encode()
    return hmac.new(bytes.fromhex(TEST_HMAC_HEX), message, hashlib.sha256).hexdigest()


def keys_by_response(db: Engine) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for response, key in rows(
        db,
        "select e.source_response_id, p.respondent_key from raw.response_event e "
        "join privacy.event_respondent p using (event_id)",
    ):
        result.setdefault(response, set()).add(key)
    return result


def test_every_screened_event_gets_the_keyed_hash_of_its_panelist_id(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=31, count=120)
    report = run_gate(db)
    assert report.pseudonymized == 120 * 4

    # one key per event, none missing, and each is exactly the HMAC computed independently here
    assert rows(
        db,
        "select count(*) from raw.response_event e left join privacy.event_respondent p using (event_id) "
        "where e.screen_state = 'passed' and p.event_id is null",
    ) == [(0,)]
    keys = keys_by_response(db)
    for line in truth:
        assert keys[line["source_response_id"]] == {expected_key(line["panelist_id"])}, line[
            "panelist_id"
        ]
    assert {
        r[0] for r in rows(db, "select distinct identity_basis from privacy.event_respondent")
    } == {"panelist_id"}
    assert rows(db, "select distinct key_version from privacy.event_respondent") == [(1,)]


def test_the_same_person_in_two_responses_is_one_respondent(fresh_db: Engine) -> None:
    db = fresh_db
    load_config(db)
    for key, response, panelist in (
        ("a1", "resp-a", "  P-FR-000555 "),
        ("a2", "resp-b", "p-fr-000555"),
    ):
        insert_event(
            db, key=key, response_id=response, survey_id=SURVEY_ID,
            created_at="2026-03-01T10:00:00.000Z", updated_at="2026-03-01T10:01:00.000Z",
            answers={**ADULT, "panelist_id": panelist}, event="responseCreated",
        )  # fmt: skip
    run_gate(db)
    keys = keys_by_response(db)
    assert keys["resp-a"] == keys["resp-b"] == {expected_key("P-FR-000555")}


def test_a_response_without_an_identity_is_anonymous_and_its_events_still_group(
    fresh_db: Engine,
) -> None:
    db = fresh_db
    load_config(db)
    common = {"survey_id": SURVEY_ID, "created_at": "2026-03-01T10:00:00.000Z"}
    insert_event(db, key="n1", response_id="anon-1", updated_at="2026-03-01T10:00:01.000Z",
                 answers=ADULT, event="responseCreated", finished=False, **common)  # fmt: skip
    insert_event(db, key="n2", response_id="anon-1", updated_at="2026-03-01T10:01:00.000Z",
                 answers=ADULT, **common)  # fmt: skip
    insert_event(db, key="n3", response_id="anon-2", updated_at="2026-03-01T10:01:00.000Z",
                 answers=ADULT, **common)  # fmt: skip
    run_gate(db)
    keys = keys_by_response(db)
    assert len(keys["anon-1"]) == 1  # both events of one response share a key
    assert keys["anon-1"] != keys["anon-2"]
    assert {
        r[0] for r in rows(db, "select distinct identity_basis from privacy.event_respondent")
    } == {"anonymous"}


def test_the_registry_records_the_version_and_a_fingerprint_never_the_key(fresh_db: Engine) -> None:
    db = fresh_db
    load_config(db)
    run_gate(db)
    assert rows(db, "select key_version, fingerprint from privacy.hmac_key_registry") == [
        (1, TEST_HMAC_KEY.fingerprint)
    ]
    dump = str(rows(db, "select * from privacy.hmac_key_registry"))
    assert TEST_HMAC_HEX not in dump


def test_without_the_key_nothing_passes_but_minors_are_still_deleted(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    truth = send_batch(
        db, secrets_dir, tmp_path, seed=21, count=300, defects=frozenset({"screener"})
    )
    minors = sum(1 for t in truth if t["expected_outcome"] == "purged_underage")
    assert minors > 0

    report = run_gate(db, key=None)
    assert report.blocked_without_key > 0
    assert report.passed == 0
    assert (
        report.purged[("cig_product_test_q1", "underage")] == minors
    )  # deletion does not need the key
    assert rows(db, "select count(*) from raw.response_event where screen_state = 'passed'") == [
        (0,)
    ]
    assert rows(db, "select count(*) from privacy.event_respondent") == [(0,)]

    again = run_gate(db)  # the key is back: everything waiting now passes
    assert again.passed == report.blocked_without_key
    assert again.pseudonymized == again.passed * 4
    assert rows(db, "select count(*) from raw.response_event where screen_state = 'pending'") == [
        (sum(1 for t in truth if t["expected_outcome"] == "purged_screener_incomplete"),)
    ]


def test_a_key_that_is_not_the_one_on_record_is_refused_and_nothing_changes(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=33, count=20)
    run_gate(db)  # records the real key's fingerprint
    send_batch(db, secrets_dir, tmp_path, seed=34, count=20)
    before = rows(db, "select screen_state, count(*) from raw.response_event group by 1 order by 1")

    wrong = HmacKey(version=1, secret=bytes.fromhex("aa" * 32))
    with pytest.raises(KeyProblem, match="not the one on record"):
        run_gate(db, key=wrong)
    assert (
        rows(db, "select screen_state, count(*) from raw.response_event group by 1 order by 1")
        == before
    )


def test_deleting_an_event_removes_its_pseudonym(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=35, count=10)
    run_gate(db)
    assert rows(db, "select count(*) from privacy.event_respondent") == [(40,)]
    with db.begin() as conn:
        conn.execute(text("set local role privacy_admin"))
        conn.execute(
            text(
                "delete from raw.response_event where event_id = (select min(event_id) from raw.response_event)"
            )
        )
    assert rows(db, "select count(*) from privacy.event_respondent") == [
        (39,)
    ]  # cascade: no orphan pseudonym


def test_only_privacy_admin_can_write_pseudonyms(fresh_db: Engine) -> None:
    db = fresh_db
    insert = "insert into privacy.event_respondent (event_id, respondent_key, identity_basis, key_version) values (1, 'k', 'anonymous', 1)"
    for role in ("transform_rw", "ingest_rw", "bi_ro"):
        with db.connect() as conn:
            conn.exec_driver_sql(f"set role {role}")
            with pytest.raises(DBAPIError) as error:
                conn.exec_driver_sql(insert)
            assert error.value.orig.pgcode == "42501"  # type: ignore[union-attr]
            conn.rollback()
    for role in ("ingest_rw", "bi_ro"):
        with db.connect() as conn:
            conn.exec_driver_sql(f"set role {role}")
            with pytest.raises(DBAPIError):
                conn.exec_driver_sql("select * from privacy.event_respondent")
            conn.rollback()


def test_the_identifier_reaches_no_analysis_table_only_its_hash_does(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=36, count=150)
    dbt(db, tmp_path, "build")  # the gate runs first, then dbt

    # staging holds no identity field, as a key or as a value
    assert rows(db, "select count(*) from staging.stg_events where answers ? 'panelist_id'") == [
        (0,)
    ]
    assert rows(
        db, "select count(*) from staging.stg_answers_long where source_field_id = 'panelist_id'"
    ) == [(0,)]
    assert rows(
        db,
        "select count(*) from intermediate.int_answers_mapped where source_field_id = 'panelist_id'",
    ) == [(0,)]
    # the respondents are there, as hashes
    assert rows(db, "select count(*) from core.dim_respondent") == [
        (len({t["panelist_id"] for t in truth}),)
    ]
    assert rows(db, "select count(*) from core.fact_response where respondent_key is null") == [
        (0,)
    ]
    assert {r[0] for r in rows(db, "select respondent_key from core.dim_respondent")} == {
        expected_key(t["panelist_id"]) for t in truth
    }

    # a scan of every text-like column of every analysis table: no panelist id anywhere (SC9 for this field)
    scanned = 0
    for schema, table, column in rows(
        db,
        "select table_schema, table_name, column_name from information_schema.columns "
        "where table_schema in ('staging', 'intermediate', 'core', 'marts') "
        "and data_type in ('text', 'character varying', 'jsonb', 'json')",
    ):
        scanned += 1
        found = rows(
            db, f'select count(*) from {schema}."{table}" where "{column}"::text ~ \'{PANELIST}\''
        )
        assert found == [(0,)], f"{schema}.{table}.{column} contains a panelist id"
    assert scanned > 20  # the scan really looked at the tables


def test_a_mutated_gate_that_forgets_the_pseudonym_is_caught(fresh_db: Engine) -> None:
    """A guard on the guard: with no respondent keys a screened event would have no pseudonym."""
    db = fresh_db
    load_config(db)
    insert_event(db, key="g1", response_id="g-1", survey_id=SURVEY_ID,
                 created_at="2026-03-01T10:00:00.000Z", updated_at="2026-03-01T10:01:00.000Z",
                 answers={**ADULT, "panelist_id": "P-FR-000900"}, event="responseCreated")  # fmt: skip
    engine = create_engine(db.url, connect_args={"options": "-c role=privacy_admin"})
    try:
        report = screen(engine, TEST_HMAC_KEY, now=datetime.now(UTC))
    finally:
        engine.dispose()
    assert report.passed == 1
    assert rows(db, "select count(*) from privacy.event_respondent") == [(1,)]
