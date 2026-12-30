"""SC6: every raw event ends in exactly one outcome. Quarantine is model logic: a response held by a blocking
rule never reaches core or the marts, a warning keeps it, and nothing disappears without being counted.

Generated responses (four events each, three of them superseded) are mixed with hand-made ones that trigger
each rule the current data can exercise.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import SURVEY_ID, dbt, insert_event, load_config, rows, send_batch

pytestmark = pytest.mark.db

ADULT = {"consent": "accepted", "age_band": "35-44"}
DESIGN = {"panel_source": "panel_fr_a", "sample_cell": "daily_35_54"}


def craft(
    db: Engine,
    response: str,
    answers: dict[str, str],
    *,
    events: int = 1,
    ahead: timedelta | None = None,
) -> None:
    """A response of `events` events: the earlier ones partial, the last one carrying every answer."""
    now = datetime.now(UTC)
    for n in range(events):
        last = n == events - 1
        moment = (now + (ahead or timedelta(0)) + timedelta(seconds=n)).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )
        insert_event(
            db, key=f"{response}-{n}", response_id=response, survey_id=SURVEY_ID,
            created_at=(now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            updated_at=moment,  # started two minutes earlier: a plausible duration, so no speed flag
            answers=answers if last else ADULT, finished=last,
            event="responseFinished" if last else ("responseCreated" if n == 0 else "responseUpdated"),
        )  # fmt: skip


@pytest.fixture
def scenario(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> dict[str, Any]:
    db = fresh_db
    load_config(db)
    truth = send_batch(db, secrets_dir, tmp_path, seed=51, count=60)
    good = {**ADULT, **DESIGN, "product_code": "384", "overall_liking": "Like very much"}
    craft(db, "held-unknown-product", {**good, "product_code": "999"}, events=3)
    craft(db, "held-no-product", {k: v for k, v in good.items() if k != "product_code"}, events=2)
    craft(db, "held-future", good, events=2, ahead=timedelta(hours=1))
    craft(db, "kept-bad-label", {**good, "overall_liking": "Quite nice, really"}, events=2)
    craft(db, "kept-unmapped-field", {**good, "mystery_field": "x"}, events=1)
    craft(db, "clean", good, events=2)
    dbt(db, tmp_path, "build")
    return {"db": db, "truth": truth}


def outcomes(db: Engine, response: str) -> list[str]:
    return [o for (o,) in rows(
        db, f"select outcome from intermediate.int_event_outcome where source_response_id = '{response}' order by event_id"
    )]  # fmt: skip


def test_sc6_every_screened_event_has_exactly_one_outcome(scenario: dict[str, Any]) -> None:
    db = scenario["db"]
    screened = rows(
        db,
        "select count(*) from raw.response_event where screen_state in ('passed', 'not_regulated')",
    )[0][0]
    assert rows(db, "select count(*) from intermediate.int_event_outcome") == [(screened,)]
    assert rows(db, "select count(distinct event_id) from intermediate.int_event_outcome") == [
        (screened,)
    ]
    assert rows(
        db,
        "select count(*) from raw.response_event e left join intermediate.int_event_outcome o using (event_id) "
        "where e.screen_state in ('passed', 'not_regulated') and o.event_id is null",
    ) == [(0,)]
    assert {o for (o,) in rows(db, "select distinct outcome from intermediate.int_event_outcome")} == {
        "accepted", "superseded", "quarantined",
    }  # fmt: skip
    assert (
        sum(
            n
            for _, n in rows(
                db, "select outcome, count(*) from intermediate.int_event_outcome group by 1"
            )
        )
        == screened
    )


def test_each_response_ends_with_the_expected_outcomes(scenario: dict[str, Any]) -> None:
    db = scenario["db"]
    # a generated response: three older versions replaced, the newest accepted
    generated = scenario["truth"][0]["source_response_id"]
    assert outcomes(db, generated) == ["superseded"] * 3 + ["accepted"]
    # a response that is clean: older version superseded, newest accepted
    assert outcomes(db, "clean") == ["superseded", "accepted"]
    # held responses: every event of them is quarantined, older versions too
    assert outcomes(db, "held-unknown-product") == ["quarantined"] * 3
    assert outcomes(db, "held-no-product") == ["quarantined"] * 2
    assert outcomes(db, "held-future") == ["quarantined"] * 2
    # an unmapped label excludes the answer, an unmapped field only warns: the response is kept
    assert outcomes(db, "kept-bad-label") == ["superseded", "accepted"]
    assert outcomes(db, "kept-unmapped-field") == ["accepted"]


def test_held_responses_never_reach_core_or_the_marts(scenario: dict[str, Any]) -> None:
    db = scenario["db"]
    held = ["held-unknown-product", "held-no-product", "held-future"]
    ids = "array[" + ",".join(f"'{r}'" for r in held) + "]"
    assert rows(
        db, f"select count(*) from core.fact_response where source_response_id = any({ids})"
    ) == [(0,)]
    assert rows(
        db,
        "select count(*) from core.fact_answer a join intermediate.int_response_latest l using (response_key) "
        f"where l.source_response_id = any({ids})",
    ) == [(0,)]
    kept = ["clean", "kept-bad-label", "kept-unmapped-field"]
    assert rows(
        db,
        "select count(*) from core.fact_response where source_response_id in ('clean', 'kept-bad-label', 'kept-unmapped-field')",
    ) == [(len(kept),)]
    # the marts hold the accepted generated responses plus the clean and kept ones (the bad label has no liking)
    generated_with_liking = sum(1 for t in scenario["truth"] if t["liking"] is not None)
    assert rows(db, "select coalesce(sum(n_liking), 0) from marts.mart_product_scores") == [
        (
            generated_with_liking + 2,
        )  # clean and kept-unmapped-field (both rated 8 "Like very much")
    ]


def test_the_quarantine_table_lists_what_failed_and_why(scenario: dict[str, Any]) -> None:
    db = scenario["db"]
    found = {
        (response, rule, severity, grain)
        for response, rule, severity, grain in rows(
            db,
            "select l.source_response_id, q.rule_code, q.severity, q.grain from quarantine.rejected_records q "
            "join staging.stg_events l using (event_id)",
        )
    }
    assert found == {
        ("held-unknown-product", "R023_unknown_product", "block", "response"),
        ("held-no-product", "R023_unknown_product", "block", "response"),
        ("held-future", "R020_future_timestamp", "block", "response"),
        ("kept-bad-label", "R012_unmapped_label", "block", "answer"),
        ("kept-unmapped-field", "R010_unmapped_field", "warn", "answer"),
    }
    # the details are field ids, keys and counts: never what a respondent typed
    details = " ".join(
        d for (d,) in rows(db, "select detail::text from quarantine.rejected_records")
    )
    assert "Quite nice" not in details
    assert "mystery_field" in details  # the field id is configuration, not content
    assert (
        json.loads(
            rows(
                db,
                "select detail::text from quarantine.rejected_records where rule_code = 'R020_future_timestamp'",
            )[0][0]
        )["minutes_ahead"]
        >= 59
    )


def test_fixing_the_source_clears_the_quarantine_on_the_next_run(
    scenario: dict[str, Any], tmp_path: Path
) -> None:
    """Quarantine is derived state: a newer, corrected event releases the response."""
    db = scenario["db"]
    assert outcomes(db, "held-unknown-product") == ["quarantined"] * 3
    now = datetime.now(UTC)
    insert_event(
        db, key="fix-1", response_id="held-unknown-product", survey_id=SURVEY_ID,
        created_at=now.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        updated_at=(now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        answers={**ADULT, **DESIGN, "product_code": "517", "overall_liking": "Like slightly"},
        event="responseUpdated",
    )  # fmt: skip
    dbt(db, tmp_path, "build")
    assert outcomes(db, "held-unknown-product") == ["superseded"] * 3 + ["accepted"]
    assert rows(
        db,
        "select count(*) from core.fact_response where source_response_id = 'held-unknown-product'",
    ) == [(1,)]
    assert rows(
        db,
        "select count(*) from quarantine.rejected_records q join staging.stg_events e using (event_id) "
        "where e.source_response_id = 'held-unknown-product'",
    ) == [(0,)]


def test_the_accounting_test_catches_an_event_without_an_outcome(
    scenario: dict[str, Any], tmp_path: Path
) -> None:
    """A guard on the guard: lose an outcome row and the dbt test fails."""
    db = scenario["db"]
    with db.begin() as conn:
        conn.exec_driver_sql("set local role transform_rw")
        conn.exec_driver_sql(
            "delete from intermediate.int_event_outcome where event_id = (select min(event_id) from intermediate.int_event_outcome)"
        )
    import os
    import subprocess
    import sys

    from tests.support.pipeline import dbt_env

    result = subprocess.run(  # noqa: S603
        [str(Path(sys.executable).parent / "dbt"), "test", "--select", "raw_events_fully_accounted",
         "--project-dir", str(Path(__file__).resolve().parents[2] / "transform"), "--no-use-colors"],
        env={**os.environ, **dbt_env(db, tmp_path)}, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode != 0
    assert "raw_events_fully_accounted" in result.stdout
