"""Task 13: 1,000 generated responses appear in mart_product_scores with the right counts and sums, and
the dashboard's own metric expressions, run on that mart, give the right scores (and nothing for a
cell under the reporting minimum). Real Postgres, real receiver code, dbt as transform_rw."""

import math
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.engine import Engine
from tests.support.pipeline import dbt, load_config, rows, send_batch

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parents[2]
DATASET = yaml.safe_load(
    (
        ROOT
        / "infra"
        / "superset"
        / "assets"
        / "datasets"
        / "warehouse"
        / "mart_product_scores.yaml"
    ).read_text(encoding="utf-8")
)
METRICS = {m["metric_name"]: m["expression"] for m in DATASET["metrics"]}
RESPONSES = 1000


@pytest.fixture(scope="module")
def built(db: Engine, tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    tmp = tmp_path_factory.mktemp("marts")
    secrets = tmp / "secrets"
    secrets.mkdir()
    # the recorded fixtures were signed with this (test-only) secret, as in the shared secrets_dir fixture
    recorded = ROOT / "tests" / "contract" / "fixtures" / "formbricks" / "webhook_secret.txt"
    (secrets / "formbricks_main_webhook_secret").write_text(
        recorded.read_text(encoding="utf-8").strip()
    )
    load_config(db)
    truth = send_batch(db, secrets, tmp, seed=13, count=RESPONSES)
    dbt(db, tmp, "build")
    return truth


def by_product(truth: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = defaultdict(lambda: {"liking": [], "pi": [], "responses": 0})
    for line in truth:
        if line["liking"] is None:
            continue
        group = out[line["product_code"]]
        group["responses"] += 1
        group["liking"].append(line["liking"])
        group["pi"].append(line["purchase_intent"])
    return out


def test_the_mart_holds_exactly_what_the_generator_sent(
    db: Engine, built: list[dict[str, Any]]
) -> None:
    expected = by_product(built)
    assert (
        sum(len(g["liking"]) for g in expected.values()) > 800
    )  # most respondents rate the product

    stored = {
        code: (n, float(total), float(squares), top2, pi_n, pi_top2, scores)
        for code, n, total, squares, top2, pi_n, pi_top2, *scores in rows(
            db,
            "select product_code, sum(n_liking), sum(liking_sum), sum(liking_sumsq), sum(liking_top2_n), "
            "sum(n_purchase_intent), sum(pi_top2_n), "
            + ", ".join(f"sum(n_liking_score_{k})" for k in range(1, 10))
            + " from marts.mart_product_scores group by 1",
        )
    }
    assert set(stored) == set(expected)
    for code, group in expected.items():
        liking, pi = group["liking"], group["pi"]
        n, total, squares, top2, pi_n, pi_top2, scores = stored[code]
        assert n == len(liking), code
        assert total == sum(liking), code
        assert squares == sum(v * v for v in liking), code
        assert top2 == sum(v >= 8 for v in liking), code
        assert pi_n == len(pi), code
        assert pi_top2 == sum(v >= 4 for v in pi), code
        assert [int(s) for s in scores] == [liking.count(k) for k in range(1, 10)], code
        assert sum(scores) == n


def test_the_score_columns_and_the_dataset_columns_agree(
    db: Engine, built: list[dict[str, Any]]
) -> None:
    real = [
        r[0]
        for r in rows(
            db,
            "select column_name from information_schema.columns "
            "where table_schema = 'marts' and table_name = 'mart_product_scores' order by ordinal_position",
        )
    ]
    assert real == [c["column_name"] for c in DATASET["columns"] if not c["expression"]]


def metric_values(
    db: Engine, where: str, group: str = "product_code"
) -> dict[str, dict[str, float | None]]:
    """Run every saved dashboard metric as the BI role does: SET ROLE bi_ro, then the metric expression."""
    selects = ", ".join(f"({expression}) as {name}" for name, expression in METRICS.items())
    with db.connect() as conn:
        conn.exec_driver_sql("set role bi_ro")
        result = (
            conn.execute(
                text(
                    f"select {group} as grp, {selects} from marts.mart_product_scores {where} group by {group}"
                )
            )
            .mappings()
            .all()
        )
        conn.rollback()
    return {
        r["grp"]: {k: (None if v is None else float(v)) for k, v in r.items() if k != "grp"}
        for r in result
    }


def test_the_dashboard_metrics_compute_the_right_scores(
    db: Engine, built: list[dict[str, Any]]
) -> None:
    expected = by_product(built)
    values = metric_values(db, "")
    for code, group in expected.items():
        liking, pi = group["liking"], group["pi"]
        n = len(liking)
        mean = sum(liking) / n
        sd = math.sqrt(sum((v - mean) ** 2 for v in liking) / (n - 1))
        got = values[code]
        assert got["respondents"] == n
        assert got["mean_liking"] == pytest.approx(mean)
        assert got["sd_liking"] == pytest.approx(sd)
        assert got["liking_top2_pct"] == pytest.approx(100 * sum(v >= 8 for v in liking) / n)
        assert got["pi_top2_pct"] == pytest.approx(100 * sum(v >= 4 for v in pi) / len(pi))
        for k in range(1, 10):
            assert got[f"liking_score_{k}_pct"] == pytest.approx(100 * liking.count(k) / n)
        assert sum(got[f"liking_score_{k}_pct"] or 0 for k in range(1, 10)) == pytest.approx(100)


def test_a_cell_under_the_reporting_minimum_shows_nothing(
    db: Engine, built: list[dict[str, Any]]
) -> None:
    cells = rows(
        db,
        "select product_code, quota_cell, sum(n_liking) from marts.mart_product_scores "
        "group by 1, 2 order by 3",
    )
    small = [(p, c) for p, c, n in cells if 0 < n < 30]
    big = [(p, c) for p, c, n in cells if n >= 30]
    assert small
    assert big
    for product, cell in small:
        got = metric_values(db, f"where product_code = '{product}' and quota_cell = '{cell}'")[
            product
        ]
        assert all(v is None for v in got.values()), (product, cell, got)
    product, cell = big[0]
    shown = metric_values(db, f"where product_code = '{product}' and quota_cell = '{cell}'")[
        product
    ]
    assert shown["mean_liking"] is not None


def test_means_are_never_averaged_over_means(db: Engine, built: list[dict[str, Any]]) -> None:
    """A product's mean over all its cells weights each cell by its n; the average of cell means differs."""
    per_cell = rows(
        db,
        "select product_code, quota_cell, sample_source, sum(liking_sum) / sum(n_liking), sum(n_liking) "
        "from marts.mart_product_scores group by 1, 2, 3",
    )
    code = per_cell[0][0]
    cells = [(float(mean), float(n)) for p, _, _, mean, n in per_cell if p == code]
    averaged = sum(m for m, _ in cells) / len(cells)
    weighted = sum(m * n for m, n in cells) / sum(n for _, n in cells)
    assert weighted != pytest.approx(averaged)
    assert metric_values(db, "")[code]["mean_liking"] == pytest.approx(weighted)


def test_the_bi_role_reads_the_marts_and_nothing_below_them(
    db: Engine, built: list[dict[str, Any]]
) -> None:
    with db.connect() as conn:
        conn.exec_driver_sql("set role bi_ro")
        assert conn.execute(text("select count(*) from marts.mart_product_scores")).scalar() > 0
        conn.rollback()
    assert rows(
        db,
        "select has_schema_privilege('bi_ro', 'core', 'usage'), has_schema_privilege('bi_ro', 'raw', 'usage'), "
        "has_schema_privilege('bi_ro', 'meta', 'usage'), has_schema_privilege('bi_ro', 'marts', 'usage')",
    ) == [(False, False, False, True)]
