"""Banding: a postcode becomes its region at the gate, and the precise value goes no further.

The generator draws a region first and a postcode inside it, so its ground truth is independent of the
pipeline's own table (`privacy.banding`).
"""

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import (
    REDACTOR,
    TEST_HMAC_KEY,
    dbt,
    load_config,
    privacy_engine,
    rows,
    send_batch,
)

from privacy.retention import tokenize_old_events

pytestmark = pytest.mark.db


@pytest.fixture
def built(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> dict[str, Any]:
    load_config(fresh_db)
    truth = send_batch(fresh_db, secrets_dir, tmp_path, seed=91, count=150)
    dbt(fresh_db, tmp_path, "build")
    accepted = [t for t in truth if t["expected_outcome"] == "accepted"]
    return {"db": fresh_db, "truth": accepted, "tmp": tmp_path}


def test_every_region_matches_the_ground_truth(built: dict[str, Any]) -> None:
    db, truth = built["db"], built["truth"]
    found = dict(rows(db, "select source_response_id, region from core.fact_response"))
    expected = {t["source_response_id"]: t["region"] for t in truth}
    assert found == expected
    assert len(set(expected.values())) >= 8  # the draw covers many regions, in both countries
    assert any(r.startswith("BE-") for r in expected.values())
    assert any(r.startswith("FR-") for r in expected.values())


def test_no_postcode_reaches_any_layer_but_raw(built: dict[str, Any]) -> None:
    db, truth = built["db"], built["truth"]
    codes = sorted({t["postcode"] for t in truth})
    assert len(codes) > 50
    pattern = r"\m(" + "|".join(codes) + r")\M"
    columns = rows(
        db,
        "select table_schema, table_name, column_name from information_schema.columns "
        "where table_schema in ('staging', 'intermediate', 'core', 'marts', 'quarantine') "
        "and data_type in ('text', 'character varying', 'jsonb')",
    )
    assert len(columns) > 20
    leaks = [
        f"{schema}.{table}.{column}"
        for schema, table, column in columns
        if rows(
            db, f'select count(*) from {schema}."{table}" where "{column}"::text ~ \'{pattern}\''
        )[0][0]
    ]
    assert leaks == []
    # while raw still holds the postcodes as received (that is what retention is for)
    assert (
        rows(db, f"select count(*) from raw.response_event where payload::text ~ '{pattern}'")[0][0]
        > 0
    )


def test_a_band_is_never_finer_than_a_region(built: dict[str, Any]) -> None:
    assert {r for (r,) in rows(built["db"], "select distinct region from core.fact_response")} <= {
        f"{c}-{r}"
        for c in ("FR", "BE")
        for r in [
            "IDF",
            "ARA",
            "PAC",
            "NAQ",
            "OCC",
            "HDF",
            "GES",
            "BRE",
            "PDL",
            "NOR",
            "BFC",
            "CVL",
            "COR",
            "DOM",
            "BRU",
            "WBR",
            "VBR",
            "ANT",
            "LIM",
            "LIE",
            "NAM",
            "HAI",
            "LUX",
            "WVL",
            "OVL",
        ]
    }


def test_retention_replaces_the_raw_postcode_by_its_band(built: dict[str, Any]) -> None:
    from datetime import UTC, datetime, timedelta

    db, truth = built["db"], built["truth"]
    with privacy_engine(db) as engine:
        tokenize_old_events(
            engine, TEST_HMAC_KEY, REDACTOR, now=datetime.now(UTC) + timedelta(days=45)
        )
    target = truth[0]
    ((payload,),) = rows(
        db,
        "select payload #> '{data,data}' from raw.response_event "
        f"where source_response_id = '{target['source_response_id']}' order by event_id desc limit 1",
    )
    assert payload["postcode"] == target["region"]
    assert target["postcode"] not in json.dumps(payload)
    # and the analysis layers did not move
    dbt(db, built["tmp"], "build")
    found = dict(rows(db, "select source_response_id, region from core.fact_response"))
    assert found == {t["source_response_id"]: t["region"] for t in truth}
