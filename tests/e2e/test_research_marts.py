"""Research marts against an independent computation from the facts (the brief's "hand-computed SQL check"):
JAR penalty groups, attribute sums, disposition, quotas, drop-off and daily quality."""

from collections import Counter, defaultdict
from pathlib import Path

import pytest
import yaml
from sqlalchemy.engine import Engine
from tests.support.pipeline import dbt, load_config, rows, send_batch

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def built(db: Engine, tmp_path_factory: pytest.TempPathFactory) -> Engine:
    tmp = tmp_path_factory.mktemp("research")
    secrets = tmp / "secrets"
    secrets.mkdir()
    recorded = (
        Path(__file__).resolve().parents[2] / "tests" / "contract" / "fixtures" / "formbricks"
    )
    (secrets / "formbricks_main_webhook_secret").write_text(
        (recorded / "webhook_secret.txt").read_text(encoding="utf-8").strip()
    )
    load_config(db)
    send_batch(db, secrets, tmp, seed=21, count=300, defects=frozenset({"screener", "quality"}))
    dbt(db, tmp, "build")
    return db


def answers(db: Engine) -> dict[str, dict[str, float]]:
    """response -> question -> value, for reportable responses with a product."""
    found: dict[str, dict[str, float]] = defaultdict(dict)
    for response, product, question, value in rows(
        db,
        "select r.response_key, r.product_code, a.question_key, a.answer_value_numeric "
        "from core.fact_response r join core.fact_answer a using (response_key) "
        "where r.is_reportable and a.answer_value_numeric is not null",
    ):
        found[response][question] = float(value)
        found[response]["product"] = product
    return found


def test_jar_penalty_groups_match_a_direct_computation(built: Engine) -> None:
    n: Counter[tuple[str, str]] = Counter()
    liking: Counter[tuple[str, str]] = Counter()
    for values in answers(built).values():
        if "strength_jar" in values and "overall_liking" in values:
            jar = values["strength_jar"]
            group = "too_little" if jar <= 2 else "just_right" if jar == 3 else "too_much"
            n[(values["product"], group)] += 1  # type: ignore[index]
            liking[(values["product"], group)] += values["overall_liking"]  # type: ignore[index]
    stored = rows(
        built,
        "select product_code, n_too_little, liking_sum_too_little, n_just_right, liking_sum_just_right, "
        "n_too_much, liking_sum_too_much from marts.mart_jar_penalty where attribute = 'strength'",
    )
    assert stored
    for product, *cells in stored:
        for index, group in enumerate(("too_little", "just_right", "too_much")):
            assert cells[2 * index] == n[(product, group)]
            assert float(cells[2 * index + 1]) == liking[(product, group)]


def test_attribute_sums_match(built: Engine) -> None:
    expected: Counter[str] = Counter()
    for values in answers(built).values():
        if "taste_liking" in values:
            expected[values["product"]] += values["taste_liking"]  # type: ignore[index]
    stored = rows(
        built,
        "select product_code, sum(rating_sum) from marts.mart_attribute_scores "
        "where attribute = 'taste' group by 1",
    )
    assert expected  # the generator sends the rating grid with --defects quality
    assert {p: float(v) for p, v in stored} == dict(expected)


def test_disposition_counts_screened_qualified_and_purged(built: Engine) -> None:
    ((screened, qualified, not_qualified, underage),) = rows(
        built,
        "select sum(n_screened), sum(n_qualified), sum(n_not_qualified), sum(n_purged_underage) "
        "from marts.mart_field_disposition",
    )
    assert screened == qualified + not_qualified
    assert 0 < qualified <= screened
    assert not_qualified > 0
    assert [(underage,)] == rows(
        built, "select sum(responses) from meta.purged_response_count where reason = 'underage'"
    )


def test_quota_targets_come_from_the_config(built: Engine) -> None:
    stored = rows(built, "select target, n_complete, n_complete_24h from marts.mart_quota_progress")
    total = rows(built, "select sum(n_complete) from marts.mart_field_disposition")[0][0]
    assert sum(n for _, n, _ in stored) == total
    assert all(recent <= n for _, n, recent in stored)


def test_dropoff_never_reaches_more_than_it_asks(built: Engine) -> None:
    stored = rows(
        built,
        "select question_key, sum(n_reached), sum(n_answered), sum(n_dropped_here) "
        "from marts.mart_question_dropoff group by 1",
    )
    total = rows(built, "select count(*) from core.fact_response")[0][0]
    by_question = {q: (reached, answered, dropped) for q, reached, answered, dropped in stored}
    assert by_question["consent"][0] == total
    assert all(answered <= reached <= total for reached, answered, _ in by_question.values())


def test_quality_daily_adds_up(built: Engine) -> None:
    mart = rows(
        built,
        "select sum(n_responses), sum(n_reportable), sum(n_speeder) from marts.mart_response_quality_daily",
    )
    direct = rows(
        built,
        "select count(*), count(*) filter (where is_reportable), "
        "count(*) filter (where 'speeder' = any(quality_flags)) from core.fact_response",
    )
    assert mart == direct


DATASETS = sorted(
    (Path(__file__).resolve().parents[2] / "infra" / "superset" / "assets" / "datasets").rglob(
        "*.yaml"
    )
)


@pytest.mark.parametrize("path", DATASETS, ids=lambda p: p.stem)
def test_every_dataset_matches_its_table_and_its_metrics_run_as_bi_ro(
    built: Engine, path: Path
) -> None:
    dataset = yaml.safe_load(path.read_text(encoding="utf-8"))
    table = dataset["table_name"]
    real = [
        r[0]
        for r in rows(
            built,
            "select column_name from information_schema.columns "
            f"where table_schema = 'marts' and table_name = '{table}' order by ordinal_position",
        )
    ]
    assert real == [c["column_name"] for c in dataset["columns"] if not c["expression"]]
    selects = ", ".join(f'({m["expression"]}) as "{m["metric_name"]}"' for m in dataset["metrics"])
    labels = [c["expression"] for c in dataset["columns"] if c["expression"]]
    with built.connect() as conn:
        conn.exec_driver_sql("set role bi_ro")
        conn.exec_driver_sql(f"select {selects} from marts.{table}".replace("%", "%%"))
        for label in labels:  # calculated columns, the readable names on the axes
            sql = f"select count(*) filter (where ({label}) is null) from marts.{table}"
            assert conn.exec_driver_sql(sql.replace("%", "%%")).scalar() == 0, label
        conn.rollback()
