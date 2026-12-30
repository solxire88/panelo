"""SC5: the quality flags against generator ground truth.

The generator injects bots, speeders, straightliners, duplicates and partials, and says which flags each
response must carry (generator/quality.py applies the brief's rules to what it generated). The dbt models
compute the flags from the raw events; precision and recall per flag must be at least 0.90.
"""

from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import (
    dbt,
    expected_question_counts,
    fact_counts,
    load_config,
    rows,
    send_batch,
)

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.db

FLAGS = (
    "bot_honeypot",
    "bot_speed",
    "speeder",
    "straightliner",
    "duplicate_superseded",
    "duplicate_payload",
    "partial",
)
MINIMUM = 0.90
COUNT = 700


@pytest.fixture(scope="module")
def scored(db: Engine, tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    work = tmp_path_factory.mktemp("quality")
    secrets = work / "secrets"
    secrets.mkdir()
    # the recorded fixtures were signed with this (test-only) secret, as in the shared secrets_dir fixture
    recorded = ROOT / "tests" / "contract" / "fixtures" / "formbricks" / "webhook_secret.txt"
    (secrets / "formbricks_main_webhook_secret").write_text(
        recorded.read_text(encoding="utf-8").strip()
    )
    load_config(db)
    truth = send_batch(
        db, secrets, work, seed=11, count=COUNT, defects=frozenset({"screener", "quality"})
    )
    out = dbt(db, work, "build")
    assert "ERROR=0" in out
    return truth


def flags_by_response(db: Engine) -> dict[str, set[str]]:
    return {
        response: set(flags)
        for response, flags in rows(
            db, "select source_response_id, quality_flags from core.fact_response"
        )
    }


def test_flag_precision_and_recall(db: Engine, scored: list[dict[str, Any]]) -> None:
    found = flags_by_response(db)
    expected = {
        t["source_response_id"]: set(t["expected_flags"])
        for t in scored
        if t["expected_outcome"] == "accepted"
    }
    assert set(found) == set(expected)  # every accepted response is in the facts, nothing else
    for flag in FLAGS:
        should = {r for r, f in expected.items() if flag in f}
        did = {r for r, f in found.items() if flag in f}
        assert len(should) >= 5, f"{flag}: the dataset has too few cases to measure ({len(should)})"
        recall = len(should & did) / len(should)
        precision = len(should & did) / len(did) if did else 0.0
        print(f"{flag:21s} cases={len(should):3d} recall={recall:.2f} precision={precision:.2f}")
        assert recall >= MINIMUM, f"{flag}: recall {recall:.2f} ({len(should & did)}/{len(should)})"
        assert precision >= MINIMUM, (
            f"{flag}: precision {precision:.2f} ({len(should & did)}/{len(did)})"
        )


def test_excluded_flags_keep_responses_out_of_the_marts_but_not_the_facts(
    db: Engine, scored: list[dict[str, Any]]
) -> None:
    by_flag = defaultdict(int)
    for (reportable,) in rows(db, "select is_reportable from core.fact_response"):
        by_flag[reportable] += 1
    assert by_flag[False] > 0
    assert by_flag[True] > 0
    # a flagged response keeps its answers in fact_answer (nothing is silently dropped)
    accepted = [t for t in scored if t["expected_outcome"] == "accepted"]
    assert fact_counts(db) == expected_question_counts(accepted)
    # the mart counts reportable responses only, and the dbt test mart_product_scores_reconciles agrees
    (mart,) = rows(db, "select coalesce(sum(n_liking), 0) from marts.mart_product_scores")[0]
    (direct,) = rows(
        db,
        "select count(*) from core.fact_answer a join core.fact_response r using (response_key) "
        "where a.question_key = 'overall_liking' and r.is_reportable",
    )[0]
    assert mart == direct
    (all_liking,) = rows(
        db, "select count(*) from core.fact_answer where question_key = 'overall_liking'"
    )[0]
    assert mart < all_liking
