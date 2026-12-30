"""The config loader against a real Postgres, acting as the transform_rw role."""

import copy
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from pipeline_common.config.loader import derive_rows, load_configs
from pipeline_common.config.models import ConfigError, SurveyConfig, load_survey_file, parse_survey

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parents[3]
REAL_CONFIG = ROOT / "config" / "surveys" / "cig_product_test_q1.yml"


@pytest.fixture
def loader_engine(db: Engine) -> Iterator[Engine]:
    """transform_rw is the role that loads config in production: every statement runs as it."""
    engine = create_engine(db.url, connect_args={"options": "-c role=transform_rw"})
    yield engine
    engine.dispose()
    with db.begin() as conn:
        conn.execute(
            text(
                "truncate meta.survey_config_version, meta.question_version, meta.field_map, "
                "meta.scale_label_map"
            )
        )


def raw_config() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load(REAL_CONFIG.read_text(encoding="utf-8")))


def survey(raw: dict[str, Any] | None = None) -> SurveyConfig:
    return parse_survey(raw or raw_config())


def count(db: Engine, table: str) -> int:
    with db.connect() as conn:
        return int(conn.execute(text(f"select count(*) from meta.{table}")).scalar() or 0)


def test_load_fills_the_history_and_the_three_derived_tables(
    db: Engine, loader_engine: Engine
) -> None:
    config = load_survey_file(REAL_CONFIG)
    report = load_configs(loader_engine, {"cig_product_test_q1.yml": config}, git_commit="abc123")
    expected = derive_rows(config)

    assert report.new_versions == ["cig_product_test_q1"]
    assert count(db, "survey_config_version") == 1
    assert count(db, "question_version") == len(expected.question_versions)
    assert count(db, "field_map") == len(expected.field_map)
    assert count(db, "scale_label_map") == len(expected.scale_labels)
    with db.connect() as conn:
        stored = conn.execute(
            text(
                "select config->>'survey_key', git_commit, length(config_sha256) from meta.survey_config_version"
            )
        ).one()
    assert tuple(stored) == ("cig_product_test_q1", "abc123", 64)


def test_a_reload_with_nothing_changed_adds_no_version(db: Engine, loader_engine: Engine) -> None:
    configs = {"s.yml": survey()}
    load_configs(loader_engine, configs)
    again = load_configs(loader_engine, configs)
    assert again.new_versions == []
    assert again.unchanged == ["cig_product_test_q1"]
    assert count(db, "survey_config_version") == 1


def test_a_changed_config_adds_a_version_and_rebuilds_the_tables(
    db: Engine, loader_engine: Engine
) -> None:
    load_configs(loader_engine, {"s.yml": survey()})
    raw = raw_config()
    liking = next(q for q in raw["questions"] if q["key"] == "overall_liking")
    liking["source_fields"] = [
        {"id": "q_liking_old", "until": date(2026, 2, 1)},
        {"id": "overall_liking", "from": date(2026, 2, 1)},
    ]
    report = load_configs(loader_engine, {"s.yml": survey(raw)})

    assert report.new_versions == ["cig_product_test_q1"]
    assert count(db, "survey_config_version") == 2
    with db.connect() as conn:
        mapped = conn.execute(
            text(
                "select f.source_field_id, f.effective_from::text, f.effective_to::text "
                "from meta.field_map f "
                "where f.source_survey_id = 'cb819f704fbb3c415d92b2f67' and f.question_key = 'overall_liking' "
                "order by f.effective_from"
            )
        ).all()
    assert [tuple(r) for r in mapped] == [
        ("q_liking_old", "-infinity", "2026-02-01"),
        ("overall_liking", "2026-02-01", None),
    ]


def test_going_back_to_an_older_config_makes_it_the_latest_again(
    db: Engine, loader_engine: Engine
) -> None:
    older = survey()
    newer_raw = raw_config()
    newer_raw["display_name"] = "A newer name"
    load_configs(loader_engine, {"s.yml": older})
    load_configs(loader_engine, {"s.yml": survey(newer_raw)})
    report = load_configs(loader_engine, {"s.yml": older})

    assert report.new_versions == ["cig_product_test_q1"]
    assert count(db, "survey_config_version") == 2  # the old row is reused, not duplicated
    with db.connect() as conn:
        latest = conn.execute(
            text(
                "select config->>'display_name' from meta.survey_config_version "
                "order by loaded_at desc, config_version_id desc limit 1"
            )
        ).scalar()
    assert latest == older.display_name


def test_rules_6_and_8_compare_with_the_stored_config_and_a_failure_changes_nothing(
    db: Engine, loader_engine: Engine
) -> None:
    load_configs(loader_engine, {"s.yml": survey()})
    before = (count(db, "survey_config_version"), count(db, "field_map"))

    changed = raw_config()
    next(q for q in changed["questions"] if q["key"] == "overall_liking")["type"] = "likert"
    changed["questions"] = [q for q in changed["questions"] if q["key"] != "improvement_comment"]
    with pytest.raises(ConfigError) as error:
        load_configs(loader_engine, {"s.yml": survey(changed)})

    text_ = "\n".join(error.value.problems)
    assert "type changed hedonic -> likert" in text_
    assert "'improvement_comment' was removed" in text_
    assert (count(db, "survey_config_version"), count(db, "field_map")) == before


def test_a_survey_missing_from_the_directory_keeps_its_mapping(
    db: Engine, loader_engine: Engine
) -> None:
    other = raw_config()
    other["survey_key"] = "second_survey"
    other["source"]["survey_ids"] = ["second_survey_id"]
    load_configs(loader_engine, {"a.yml": survey(), "b.yml": survey(other)})
    both = count(db, "field_map")

    load_configs(loader_engine, {"a.yml": survey()})  # b.yml is gone from the directory
    assert count(db, "field_map") == both
    with db.connect() as conn:
        surveys = {
            r[0] for r in conn.execute(text("select distinct survey_key from meta.field_map"))
        }
    assert surveys == {"cig_product_test_q1", "second_survey"}


def test_the_same_scale_name_in_two_surveys_does_not_collide(
    db: Engine, loader_engine: Engine
) -> None:
    other = raw_config()
    other["survey_key"] = "second_survey"
    other["source"]["survey_ids"] = ["second_survey_id"]
    other["scales"]["hedonic_9"]["labels"][9] = ["love it"]
    load_configs(loader_engine, {"a.yml": survey(), "b.yml": survey(other)})
    with db.connect() as conn:
        values = {
            r[0]: r[1]
            for r in conn.execute(
                text(
                    "select scale_key, value from meta.scale_label_map where label_normalized = 'love it'"
                )
            )
        }
    assert values == {"second_survey:hedonic_9": 9}


def test_label_lookup_in_postgres_matches_the_python_normalization(
    db: Engine, loader_engine: Engine
) -> None:
    load_configs(loader_engine, {"s.yml": survey()})
    with db.connect() as conn:
        value = conn.execute(
            text(
                "select value from meta.scale_label_map where scale_key = 'cig_product_test_q1:hedonic_9' "
                "and label_normalized = lower(btrim(normalize(:label, NFKC)))"
            ),
            {"label": "  J'AIME Modérément "},
        ).scalar()
    assert value == 7


def test_other_roles_cannot_read_the_config_tables(db: Engine, loader_engine: Engine) -> None:
    load_configs(loader_engine, {"s.yml": survey()})
    for role in ("bi_ro", "ingest_rw"):
        with db.connect() as conn:
            conn.exec_driver_sql(f"set role {role}")
            with pytest.raises(DBAPIError) as error:
                conn.exec_driver_sql("select * from meta.field_map")
            assert error.value.orig.pgcode == "42501"  # type: ignore[union-attr]
            conn.rollback()


def test_transform_rw_cannot_delete_from_the_history(loader_engine: Engine) -> None:
    load_configs(loader_engine, {"s.yml": survey()})
    with loader_engine.connect() as conn, pytest.raises(DBAPIError) as error:
        conn.exec_driver_sql("delete from meta.survey_config_version")
    assert error.value.orig.pgcode == "42501"  # type: ignore[union-attr]
