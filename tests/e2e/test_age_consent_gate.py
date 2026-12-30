"""SC13 and SC14: no under-18 and no no-consent response in any layer, each counted exactly once.

Real Postgres, the real receiver code, the real gate as privacy_admin, and dbt as transform_rw. The
generator injects under-18 (3%), refused-consent (3%) and unanswered-consent (1%) responses and writes the
ground truth; the gate and everything after it must agree with that truth.
"""

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from tests.support.pipeline import (
    CONFIG,
    SURVEY_ID,
    TEST_HMAC_KEY,
    dbt,
    insert_event,
    load_config,
    rows,
    run_gate,
    send_batch,
)

from pipeline_common.config.models import SurveyConfig, parse_survey
from privacy.gate import screen

pytestmark = pytest.mark.db

DEFECTS = frozenset({"screener"})
SURVEY_KEY = "cig_product_test_q1"
ADULT = {"consent": "accepted", "age_band": "35-44", "product_code": "384"}


def counts(truth: list[dict[str, Any]]) -> Counter[str]:
    return Counter(line["expected_outcome"] for line in truth)


def response_ids(truth: list[dict[str, Any]], outcome: str) -> list[str]:
    return [line["source_response_id"] for line in truth if line["expected_outcome"] == outcome]


def raw_events_of(db: Engine, response_ids: list[str]) -> int:
    return int(
        rows(
            db,
            "select count(*) from raw.response_event where source_response_id = any(array["
            + ",".join(f"'{r}'" for r in response_ids or ["-"])
            + "])",
        )[0][0]
    )


def layer_rows_of(db: Engine, response_ids: list[str]) -> dict[str, int]:
    """Rows about these responses in every dbt layer (the check behind 'no layer')."""
    ids = "array[" + ",".join(f"'{r}'" for r in response_ids or ["-"]) + "]"
    queries = {
        "stg_events": f"select count(*) from staging.stg_events where source_response_id = any({ids})",
        "stg_answers_long": f"select count(*) from staging.stg_answers_long where source_response_id = any({ids})",
        "int_response_latest": f"select count(*) from intermediate.int_response_latest where source_response_id = any({ids})",
        "int_answers_mapped": f"select count(*) from intermediate.int_answers_mapped where source_response_id = any({ids})",
        "fact_response": f"select count(*) from core.fact_response where source_response_id = any({ids})",
    }
    return {name: int(rows(db, sql)[0][0]) for name, sql in queries.items()}


def purge_counts(db: Engine) -> dict[tuple[str, str], int]:
    return {
        (survey, reason): n
        for survey, reason, n in rows(
            db,
            "select survey_key, reason, sum(responses) from meta.purged_response_count group by 1, 2",
        )
    }


def test_sc13_sc14_failing_responses_reach_no_layer_and_are_counted_once(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=21, count=600, defects=DEFECTS)
    outcome = counts(truth)
    assert outcome["purged_underage"] >= 5
    assert outcome["purged_no_consent"] >= 5
    assert outcome["purged_screener_incomplete"] >= 1

    underage = response_ids(truth, "purged_underage")
    refused = response_ids(truth, "purged_no_consent")
    unanswered = response_ids(truth, "purged_screener_incomplete")
    accepted = response_ids(truth, "accepted")

    # --- the first gate run: refusals and minors are deleted at once, the unanswered wait
    report = screen_as_admin(db)
    assert report.purged[(SURVEY_KEY, "underage")] == outcome["purged_underage"]
    assert report.purged[(SURVEY_KEY, "no_consent")] == outcome["purged_no_consent"]
    assert report.passed == outcome["accepted"]
    assert report.pending == outcome["purged_screener_incomplete"]
    assert raw_events_of(db, underage) == 0
    assert raw_events_of(db, refused) == 0
    assert raw_events_of(db, unanswered) == outcome["purged_screener_incomplete"]  # still waiting
    assert rows(db, "select count(*) from raw.response_event where screen_state = 'pending'") == [
        (outcome["purged_screener_incomplete"],)
    ]

    # --- dbt builds everything; not one failing or waiting response is in any layer
    dbt(db, tmp_path, "build")
    for failing in (underage, refused, unanswered):
        assert set(layer_rows_of(db, failing).values()) == {0}, failing
    assert rows(db, "select count(*) from core.fact_response") == [(len(accepted),)]
    assert layer_rows_of(db, accepted)["fact_response"] == len(accepted)

    # --- marts hold exactly the accepted responses' ratings (nothing from a minor or a refusal)
    with_liking = [
        t for t in truth if t["expected_outcome"] == "accepted" and t["liking"] is not None
    ]
    assert rows(db, "select coalesce(sum(n_liking), 0) from marts.mart_product_scores") == [
        (len(with_liking),)
    ]
    assert rows(db, "select coalesce(sum(liking_sum), 0) from marts.mart_product_scores") == [
        (sum(t["liking"] for t in with_liking),)
    ]

    # --- each failing response is counted exactly once, in the right reason
    assert purge_counts(db) == {
        (SURVEY_KEY, "underage"): outcome["purged_underage"],
        (SURVEY_KEY, "no_consent"): outcome["purged_no_consent"],
    }

    # --- a day later the unanswered responses expire and are counted as screener_incomplete
    later = datetime.now(UTC) + timedelta(hours=25)
    expired = screen_as_admin(db, now=later)
    assert (
        expired.purged[(SURVEY_KEY, "screener_incomplete")] == outcome["purged_screener_incomplete"]
    )
    assert raw_events_of(db, unanswered) == 0
    assert rows(db, "select count(*) from raw.response_event where screen_state = 'pending'") == [
        (0,)
    ]
    assert purge_counts(db) == {
        (SURVEY_KEY, "underage"): outcome["purged_underage"],
        (SURVEY_KEY, "no_consent"): outcome["purged_no_consent"],
        (SURVEY_KEY, "screener_incomplete"): outcome["purged_screener_incomplete"],
    }

    # --- running the gate again changes nothing and counts nothing
    again = screen_as_admin(db, now=later + timedelta(hours=1))
    assert (again.purged_total, again.passed, again.pending) == (0, 0, 0)
    assert sum(purge_counts(db).values()) == sum(
        outcome[k] for k in ("purged_underage", "purged_no_consent", "purged_screener_incomplete")
    )

    # --- the audit log holds counts only, one row per run that purged something
    audit = rows(
        db,
        "select action_type, actor, target::text, rows_affected::text from audit.privacy_action order by 1, started_at",
    )
    assert [a[0] for a in audit] == ["screen_purge", "screen_purge"]
    for _, actor, target, affected in audit:
        assert actor == "screen_and_pseudonymize"
        for response in underage + refused + unanswered:
            assert response not in target
            assert response not in affected
        assert "35-44" not in target
        assert "panelist" not in target.lower()


def screen_as_admin(db: Engine, *, now: datetime | None = None):  # type: ignore[no-untyped-def]
    return run_gate(db, now=now)


def test_a_late_event_of_a_purged_response_is_deleted_but_not_counted_again(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=22, count=200, defects=DEFECTS)
    run_gate(db)
    before = purge_counts(db)
    minor = response_ids(truth, "purged_underage")[0]
    assert raw_events_of(db, [minor]) == 0

    insert_event(
        db, key="late-minor", response_id=minor, survey_id=SURVEY_ID,
        created_at="2026-03-01T10:00:00.000Z", updated_at="2026-03-01T10:05:00.000Z",
        answers={"consent": "accepted", "age_band": "Under 18"}, event="responseUpdated", finished=False,
    )  # fmt: skip
    assert raw_events_of(db, [minor]) == 1
    run_gate(db)
    assert raw_events_of(db, [minor]) == 0  # deleted again
    assert purge_counts(db) == before  # and not counted a second time


def test_a_response_that_passed_and_then_refuses_consent_is_removed_from_every_layer(
    fresh_db: Engine, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    common = {
        "survey_id": SURVEY_ID,
        "response_id": "flip-1",
        "created_at": "2026-03-01T10:00:00.000Z",
    }
    insert_event(db, key="f1", updated_at="2026-03-01T10:00:01.000Z", answers={"consent": "accepted"},
                 finished=False, event="responseCreated", **common)  # fmt: skip
    insert_event(db, key="f2", updated_at="2026-03-01T10:01:00.000Z",
                 answers={**ADULT, "overall_liking": "Like very much"}, **common)  # fmt: skip
    dbt(db, tmp_path, "build")
    assert layer_rows_of(db, ["flip-1"])["fact_response"] == 1
    assert layer_rows_of(db, ["flip-1"])["stg_answers_long"] > 0
    assert purge_counts(db) == {}

    # the respondent withdraws consent in the survey tool: a newer event arrives
    insert_event(db, key="f3", updated_at="2026-03-01T10:09:00.000Z",
                 answers={"consent": "dismissed", "age_band": "35-44"}, event="responseUpdated",
                 finished=False, **common)  # fmt: skip
    report = run_gate(db)
    assert report.purged[(SURVEY_KEY, "no_consent")] == 1
    assert report.staging_rows_deleted > 0  # what it had left in staging is removed with it
    assert raw_events_of(db, ["flip-1"]) == 0
    assert rows(
        db,
        "select count(*) from staging.stg_events where source_response_id = 'flip-1'",
    ) == [(0,)]
    assert rows(
        db, "select count(*) from staging.stg_answers_long where source_response_id = 'flip-1'"
    ) == [(0,)]

    dbt(db, tmp_path, "build")  # the derived layers rebuild without it
    assert set(layer_rows_of(db, ["flip-1"]).values()) == {0}
    assert purge_counts(db) == {(SURVEY_KEY, "no_consent"): 1}


def unregulated_config() -> SurveyConfig:
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    raw["regulated"] = False
    del raw["screener"]
    raw["reporting"] = {"min_cell_size": 5}
    return parse_survey(raw)


def test_an_unregulated_survey_skips_the_gate(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db, unregulated_config())
    truth = send_batch(db, secrets_dir, tmp_path, seed=23, count=100, defects=DEFECTS)
    report = run_gate(db)
    assert report.purged_total == 0
    assert report.not_regulated == len(truth)
    assert rows(db, "select distinct screen_state from raw.response_event") == [("not_regulated",)]
    assert rows(db, "select count(*) from raw.response_event where screened_at is null") == [(0,)]
    dbt(db, tmp_path, "build")
    assert rows(db, "select count(*) from core.fact_response") == [(len(truth),)]
    assert purge_counts(db) == {}


def test_a_survey_nobody_configured_cannot_pass_and_is_deleted_after_seven_days(
    fresh_db: Engine, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    insert_event(db, key="u1", response_id="orphan-1", survey_id="no-config-for-this",
                 created_at="2026-03-01T10:00:00.000Z", updated_at="2026-03-01T10:01:00.000Z",
                 answers=ADULT, event="responseCreated")  # fmt: skip
    now = datetime.now(UTC)
    assert run_gate(db, now=now).pending == 1
    assert run_gate(db, now=now + timedelta(days=6)).pending == 1  # still waiting for a config
    dbt(db, tmp_path, "build")
    assert rows(db, "select count(*) from core.fact_response") == [
        (0,)
    ]  # never visible to a transform

    report = run_gate(db, now=now + timedelta(days=8))
    assert report.purged[("unknown", "screener_incomplete")] == 1
    assert raw_events_of(db, ["orphan-1"]) == 0
    assert purge_counts(db) == {("unknown", "screener_incomplete"): 1}


def test_unrecognised_answers_fail_closed(fresh_db: Engine) -> None:
    db = fresh_db
    load_config(db)
    base = {
        "survey_id": SURVEY_ID,
        "created_at": "2026-03-01T10:00:00.000Z",
        "event": "responseCreated",
    }
    insert_event(db, key="m1", response_id="maybe-consent", updated_at="2026-03-01T10:01:00.000Z",
                 answers={"consent": "maybe", "age_band": "35-44"}, **base)  # fmt: skip
    insert_event(db, key="m2", response_id="odd-age", updated_at="2026-03-01T10:01:00.000Z",
                 answers={"consent": "accepted", "age_band": "forty"}, **base)  # fmt: skip
    now = datetime.now(UTC)

    first = run_gate(db, now=now)
    assert first.purged[(SURVEY_KEY, "no_consent")] == 1  # not explicit consent: refused
    assert first.pending == 1  # cannot prove adulthood: waits
    assert raw_events_of(db, ["maybe-consent"]) == 0
    assert raw_events_of(db, ["odd-age"]) == 1
    assert rows(
        db, "select screen_state from raw.response_event where source_response_id = 'odd-age'"
    ) == [("pending",)]

    second = run_gate(db, now=now + timedelta(hours=25))
    assert second.purged[(SURVEY_KEY, "screener_incomplete")] == 1
    assert raw_events_of(db, ["odd-age"]) == 0


def test_only_privacy_admin_can_run_the_gate_and_a_refusal_changes_nothing(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=24, count=50, defects=DEFECTS)
    before = rows(
        db,
        "select count(*), count(*) filter (where screen_state = 'pending') from raw.response_event",
    )
    for role in ("transform_rw", "ingest_rw", "bi_ro"):
        engine = create_engine(db.url, connect_args={"options": f"-c role={role}"})
        try:
            with pytest.raises(DBAPIError):
                screen(engine, TEST_HMAC_KEY)
        finally:
            engine.dispose()
    assert (
        rows(
            db,
            "select count(*), count(*) filter (where screen_state = 'pending') from raw.response_event",
        )
        == before
    )
    assert rows(db, "select count(*) from meta.purged_response_count") == [(0,)]
    assert rows(db, "select count(*) from audit.privacy_action") == [(0,)]


def test_the_gate_leaves_non_screening_columns_untouched(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=25, count=30)
    snapshot = "select md5(string_agg(payload::text || payload_sha256::text || dedupe_key, '|' order by event_id)) from raw.response_event"
    before = rows(db, snapshot)
    run_gate(db)
    assert rows(db, snapshot) == before  # payloads are exactly as received
    assert rows(
        db,
        "select count(*) from raw.response_event where screen_state = 'passed' and screened_at is not null",
    ) == rows(db, "select count(*) from raw.response_event")
