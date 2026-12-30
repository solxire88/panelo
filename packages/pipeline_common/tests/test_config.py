import copy
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from pipeline_common.config.cli import main, read_directory
from pipeline_common.config.loader import config_hash, derive_rows, scale_key
from pipeline_common.config.models import (
    ConfigError,
    SurveyConfig,
    load_survey_file,
    normalize_label,
    parse_survey,
)
from pipeline_common.config.validate import validate_all, validate_one

ROOT = Path(__file__).resolve().parents[3]
REAL_CONFIG = ROOT / "config" / "surveys" / "cig_product_test_q1.yml"


@pytest.fixture
def raw() -> dict[str, Any]:
    """The real survey config as a plain dict, to be broken one way at a time."""
    return copy.deepcopy(yaml.safe_load(REAL_CONFIG.read_text(encoding="utf-8")))


def problems_of(raw: dict[str, Any]) -> list[str]:
    return validate_one(parse_survey(raw))


def question(raw: dict[str, Any], key: str) -> dict[str, Any]:
    return next(q for q in raw["questions"] if q["key"] == key)


# ---------------------------------------------------------------- the real file


def test_the_repository_config_is_valid() -> None:
    config = load_survey_file(REAL_CONFIG)
    assert config.survey_key == "cig_product_test_q1"
    assert validate_one(config) == []


def test_cli_validate_accepts_the_repository_configs(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["config", "validate", "--dir", str(ROOT / "config" / "surveys")]) == 0
    assert "cig_product_test_q1" in capsys.readouterr().out


# ---------------------------------------------------------------- the model


def test_unknown_top_level_key_is_an_error_not_ignored(raw: dict[str, Any]) -> None:
    raw["qustions"] = []
    with pytest.raises(ConfigError, match="qustions"):
        parse_survey(raw)


def test_unknown_spec_version_is_refused(raw: dict[str, Any]) -> None:
    raw["spec_version"] = 2
    with pytest.raises(ConfigError, match="spec_version"):
        parse_survey(raw)


@pytest.mark.parametrize("bad", ["Cig", "1abc", "a", "has-dash", "x" * 50])
def test_survey_key_must_be_a_slug(raw: dict[str, Any], bad: str) -> None:
    raw["survey_key"] = bad
    with pytest.raises(ConfigError, match="survey_key"):
        parse_survey(raw)


def test_unquoted_option_key_that_yaml_reads_as_a_number_is_caught(tmp_path: Path) -> None:
    """18_24 is the integer 1824 in YAML 1.1: it must be quoted, and the error says where."""
    text = REAL_CONFIG.read_text(encoding="utf-8").replace('"18_24":', "18_24:")
    path = tmp_path / "s.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=r"options\.1824"):
        load_survey_file(path)


def test_not_a_mapping_and_broken_yaml_are_reported(tmp_path: Path) -> None:
    (tmp_path / "a.yml").write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="mapping"):
        load_survey_file(tmp_path / "a.yml")
    (tmp_path / "b.yml").write_text("key: [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_survey_file(tmp_path / "b.yml")


def test_label_wording_accepts_languages_as_plain_keys(raw: dict[str, Any]) -> None:
    config = parse_survey(raw)
    label = config.questions[0].labels[0]
    assert label.from_ == date(2026, 1, 1)
    assert set(label.texts) == {"fr", "en"}


def test_normalize_label_matches_what_postgres_computes() -> None:
    assert normalize_label("  J'AIME  Modérément ") == "j'aime  modérément"
    assert normalize_label("ﬁne") == "fine"  # NFKC folds the ligature
    assert normalize_label("\uff2cike") == "like"  # and full-width letters (U+FF2C)


# ---------------------------------------------------------------- validation rules


def test_rule_2_scaled_question_needs_a_defined_scale(raw: dict[str, Any]) -> None:
    question(raw, "overall_liking")["scale"] = "nope"
    assert any("not defined in scales" in p for p in problems_of(raw))
    del question(raw, "overall_liking")["scale"]
    assert any("needs a scale" in p for p in problems_of(raw))


def test_rule_2_one_label_cannot_map_to_two_values(raw: dict[str, Any]) -> None:
    raw["scales"]["hedonic_9"]["labels"][2] = ["Like extremely"]  # also the label of 9
    assert any("maps to both" in p for p in problems_of(raw))


def test_rule_2_labels_are_compared_after_normalization(raw: dict[str, Any]) -> None:
    raw["scales"]["hedonic_9"]["labels"][2] = ["  LIKE EXTREMELY "]
    assert any("maps to both" in p for p in problems_of(raw))


def test_rule_2_one_label_cannot_belong_to_two_options(raw: dict[str, Any]) -> None:
    question(raw, "smoker_type")["options"]["never"] = ["I smoke every day"]
    assert any("belongs to options" in p for p in problems_of(raw))


def test_scale_labels_must_lie_inside_the_scale() -> None:
    with pytest.raises(ConfigError, match="outside"):
        parse_survey_with_scale({"min": 1, "max": 5, "labels": {7: ["x"]}})


def parse_survey_with_scale(scale: dict[str, Any]) -> SurveyConfig:
    raw = yaml.safe_load(REAL_CONFIG.read_text(encoding="utf-8"))
    raw["scales"]["pi_5"] = scale
    return parse_survey(raw)


def test_rule_3_source_field_dates_must_chain_without_gap_or_overlap(raw: dict[str, Any]) -> None:
    liking = question(raw, "overall_liking")
    liking["source_fields"] = [
        {"id": "q_old", "until": date(2026, 2, 1)},
        {"id": "overall_liking", "from": date(2026, 2, 1)},
    ]
    assert problems_of(raw) == []

    liking["source_fields"][1]["from"] = date(2026, 1, 20)
    assert any("overlap" in p for p in problems_of(raw))

    liking["source_fields"][1]["from"] = date(2026, 3, 1)
    assert any("gap" in p for p in problems_of(raw))

    liking["source_fields"] = [{"id": "q_old"}, {"id": "overall_liking", "from": date(2026, 2, 1)}]
    assert any("no end date" in p for p in problems_of(raw))


def test_rule_4_a_field_id_belongs_to_one_place(raw: dict[str, Any]) -> None:
    raw["hidden_fields"]["quota_cell"] = "overall_liking"
    assert any("field id 'overall_liking' is used by" in p for p in problems_of(raw))
    raw["hidden_fields"]["quota_cell"] = "sample_cell"
    question(raw, "purchase_intent")["source_fields"] = [{"id": "overall_liking"}]
    assert any(
        "question 'overall_liking' and question 'purchase_intent'" in p for p in problems_of(raw)
    )


def test_rule_7_label_dates_ascend_and_every_language_is_present(raw: dict[str, Any]) -> None:
    liking = question(raw, "overall_liking")
    liking["labels"].append({"from": date(2025, 6, 1), "en": "older", "fr": "plus ancien"})
    assert any("strictly ascending" in p for p in problems_of(raw))

    liking["labels"] = [{"from": date(2026, 1, 1), "en": "only english"}]
    assert any("lacks language" in p for p in problems_of(raw))

    liking["labels"] = [{"from": date(2026, 1, 1), "en": "a", "fr": "b", "de": "c"}]
    assert any("not in languages" in p for p in problems_of(raw))


def test_rule_10_jar_needs_a_five_point_scale_and_a_hedonic_penalty_target(
    raw: dict[str, Any],
) -> None:
    jar = question(raw, "strength_jar")
    jar["penalty_on"] = "purchase_intent"
    assert any("must be a hedonic question" in p for p in problems_of(raw))
    del jar["penalty_on"]
    assert any("must name a hedonic question" in p for p in problems_of(raw))
    jar["penalty_on"] = "overall_liking"
    jar["scale"] = "hedonic_9"
    assert any("needs a 1-5 scale" in p for p in problems_of(raw))


def test_penalty_on_is_only_for_jar(raw: dict[str, Any]) -> None:
    question(raw, "purchase_intent")["penalty_on"] = "overall_liking"
    assert any("only for jar" in p for p in problems_of(raw))


def test_duplicate_question_keys_and_positions(raw: dict[str, Any]) -> None:
    question(raw, "age_band")["key"] = "consent"
    question(raw, "smoker_type")["position"] = 1
    found = problems_of(raw)
    assert any("'consent' appears more than once" in p for p in found)
    assert any("position 1 is used" in p for p in found)


def test_regulated_needs_a_screener(raw: dict[str, Any]) -> None:
    del raw["screener"]
    assert any("regulated: true needs a screener" in p for p in problems_of(raw))
    raw["regulated"] = False
    assert problems_of(raw) == []


def test_rule_9_the_screener_must_point_at_real_questions_and_options(raw: dict[str, Any]) -> None:
    raw["screener"]["consent_field"] = "nope"
    assert any("'nope' is not a question key" in p for p in problems_of(raw))

    raw["screener"]["consent_field"] = "overall_liking"  # a hedonic question, not a choice
    assert any("must be a single_choice question" in p for p in problems_of(raw))


def test_rule_9_screener_values_must_be_options_of_their_question(raw: dict[str, Any]) -> None:
    raw["screener"]["consent_value"] = "yes"
    raw["screener"]["underage_values"] = ["under_18", "minor"]
    raw["screener"]["qualifying_values"] = ["chain_smoker"]
    found = problems_of(raw)
    assert any("consent_value ['yes']" in p for p in found)
    assert any("underage_values ['minor']" in p for p in found)
    assert any("qualifying_values ['chain_smoker']" in p for p in found)


def test_rule_9_consent_is_asked_first_and_age_second(raw: dict[str, Any]) -> None:
    question(raw, "consent")["position"] = 3
    question(raw, "smoker_type")["position"] = 1
    found = problems_of(raw)
    assert any("consent question must have position 1" in p for p in found)
    question(raw, "consent")["position"] = 1
    question(raw, "smoker_type")["position"] = 3
    question(raw, "age_band")["position"] = 9
    assert any("age question must have position 2" in p for p in problems_of(raw))


@pytest.mark.parametrize("floor", [5, 29])
def test_rule_9_a_regulated_survey_refuses_a_reporting_floor_under_30(
    raw: dict[str, Any], floor: object
) -> None:
    raw["reporting"] = {"min_cell_size": floor}
    assert any("at least 30" in p for p in problems_of(raw))
    raw["reporting"] = {"min_cell_size": 30}
    assert not any("at least 30" in p for p in problems_of(raw))


def test_a_reporting_floor_that_is_not_a_number_is_refused_by_field(raw: dict[str, Any]) -> None:
    raw["reporting"] = {"min_cell_size": "thirty"}
    with pytest.raises(ConfigError, match=r"reporting\.min_cell_size"):
        problems_of(raw)


def test_an_unregulated_survey_needs_no_screener(raw: dict[str, Any]) -> None:
    raw["regulated"] = False
    del raw["screener"]
    raw["reporting"] = {"min_cell_size": 5}
    assert problems_of(raw) == []


def test_rule_1_survey_key_and_survey_ids_are_unique_across_files(raw: dict[str, Any]) -> None:
    first = parse_survey(raw)
    same_key = parse_survey(copy.deepcopy(raw))
    assert any("already used by" in p for p in validate_all({"a.yml": first, "b.yml": same_key}))

    other = copy.deepcopy(raw)
    other["survey_key"] = "another_survey"
    found = validate_all({"a.yml": first, "b.yml": parse_survey(other)})
    assert any("already belongs to cig_product_test_q1" in p for p in found)

    other["source"]["survey_ids"] = ["different_id"]
    assert validate_all({"a.yml": first, "b.yml": parse_survey(other)}) == []


def test_rule_6_type_and_scale_cannot_change_on_an_existing_key(raw: dict[str, Any]) -> None:
    previous = parse_survey(raw)
    changed = copy.deepcopy(raw)
    question(changed, "overall_liking")["type"] = "likert"
    question(changed, "purchase_intent")["scale"] = "hedonic_9"
    found = validate_all({"s.yml": parse_survey(changed)}, {"cig_product_test_q1": previous})
    assert any("type changed hedonic -> likert" in p for p in found)
    assert any("scale changed pi_5 -> hedonic_9" in p for p in found)
    assert validate_all({"s.yml": previous}, {"cig_product_test_q1": previous}) == []


def test_rule_8_a_loaded_question_cannot_be_deleted(raw: dict[str, Any]) -> None:
    previous = parse_survey(raw)
    removed = copy.deepcopy(raw)
    removed["questions"] = [q for q in removed["questions"] if q["key"] != "improvement_comment"]
    found = validate_all({"s.yml": parse_survey(removed)}, {"cig_product_test_q1": previous})
    assert any("'improvement_comment' was removed" in p for p in found)

    kept = copy.deepcopy(raw)
    question(kept, "improvement_comment")["effective_to"] = date(2026, 6, 1)
    assert validate_all({"s.yml": parse_survey(kept)}, {"cig_product_test_q1": previous}) == []


# ---------------------------------------------------------------- derived rows and hashing


def test_derived_rows_for_the_repository_config() -> None:
    config = load_survey_file(REAL_CONFIG)
    rows = derive_rows(config)
    assert len(rows.question_versions) == 13  # 12 questions; taste_liking has two wording eras
    # 11 answer fields (7 questions and 4 attribute ratings) + 5 hidden fields, for each of the two survey ids
    assert len(rows.field_map) == (13 + 6) * 2  # 11 questions, 5 hidden fields, 1 pii field
    by_field = {(r["source_survey_id"], r["source_field_id"]): r for r in rows.field_map}
    jar = by_field[("cb819f704fbb3c415d92b2f67", "jar_strength")]
    assert (jar["question_key"], jar["role"]) == ("strength_jar", "answer")
    hidden = by_field[("cb819f704fbb3c415d92b2f67", "sample_cell")]
    assert (hidden["question_key"], hidden["role"]) == ("quota_cell", "hidden")
    assert hidden["effective_from"] == "-infinity"
    labels = {(r["scale_key"], r["label"]): r["value"] for r in rows.scale_labels}
    assert labels[(scale_key("cig_product_test_q1", "hedonic_9"), "like moderately")] == 7
    assert labels[(scale_key("cig_product_test_q1", "hedonic_9"), "j'aime modérément")] == 7


def test_field_renames_become_dated_field_map_rows(raw: dict[str, Any]) -> None:
    question(raw, "overall_liking")["source_fields"] = [
        {"id": "q_old", "until": date(2026, 2, 1)},
        {"id": "overall_liking", "from": date(2026, 2, 1)},
    ]
    rows = [
        r for r in derive_rows(parse_survey(raw)).field_map if r["question_key"] == "overall_liking"
    ]
    old = next(r for r in rows if r["source_field_id"] == "q_old")
    new = next(r for r in rows if r["source_field_id"] == "overall_liking")
    assert (old["effective_from"], old["effective_to"]) == ("-infinity", date(2026, 2, 1))
    assert (new["effective_from"], new["effective_to"]) == ("2026-02-01", None)


def test_wording_history_becomes_question_versions(raw: dict[str, Any]) -> None:
    question(raw, "overall_liking")["labels"].append(
        {"from": date(2026, 2, 1), "en": "newer wording", "fr": "nouvelle formulation"}
    )
    versions = [
        r
        for r in derive_rows(parse_survey(raw)).question_versions
        if r["question_key"] == "overall_liking"
    ]
    assert [(v["version_no"], v["effective_from"], v["effective_to"]) for v in versions] == [
        (1, date(2026, 1, 1), date(2026, 2, 1)),
        (2, date(2026, 2, 1), None),
    ]
    assert versions[1]["label_en"] == "newer wording"


def test_hash_ignores_key_order_and_changes_with_content(raw: dict[str, Any]) -> None:
    reordered = dict(reversed(list(raw.items())))
    assert config_hash(parse_survey(raw)) == config_hash(parse_survey(reordered))
    raw["display_name"] = "Renamed"
    assert config_hash(parse_survey(raw)) != config_hash(load_survey_file(REAL_CONFIG))


def test_read_directory_collects_every_problem(tmp_path: Path) -> None:
    (tmp_path / "bad1.yml").write_text("spec_version: 1\n", encoding="utf-8")
    (tmp_path / "bad2.yml").write_text("- list\n", encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        read_directory(tmp_path)
    text = "\n".join(error.value.problems)
    assert "bad1.yml" in text
    assert "bad2.yml" in text
    with pytest.raises(ConfigError, match="no survey files"):
        read_directory(tmp_path / "missing")


# ---------------------------------------------------------------- pii.fields (rules 4 and 5)


def test_a_band_field_needs_a_band_and_only_a_band_field_may_have_one(raw: dict[str, Any]) -> None:
    raw["pii"]["fields"][0].pop("band")
    with pytest.raises(ConfigError, match="needs a band"):
        parse_survey(raw)
    raw["pii"]["fields"][0].update(band="region_fr_be", action="drop")
    with pytest.raises(ConfigError, match="only for action band"):
        parse_survey(raw)


def test_an_unknown_action_or_band_is_refused(raw: dict[str, Any]) -> None:
    raw["pii"]["fields"][0]["band"] = "zodiac"
    with pytest.raises(ConfigError):
        parse_survey(raw)
    raw["pii"]["fields"][0].update(band="region_fr_be", action="shred")
    with pytest.raises(ConfigError):
        parse_survey(raw)


def test_rule_4_a_pii_field_id_cannot_also_be_a_hidden_field(raw: dict[str, Any]) -> None:
    raw["hidden_fields"]["zip"] = "postcode"
    assert any("postcode" in p and "rule 4" in p for p in problems_of(raw))


def test_rule_5_an_identity_field_may_be_a_hashed_pii_field(raw: dict[str, Any]) -> None:
    raw["pii"]["fields"].append(
        {"source_field": "email", "canonical": "email", "action": "hmac", "normalize": "email"}
    )
    raw["respondent"]["identity_fields"] = ["email", "panelist_id"]
    assert problems_of(raw) == []
    raw["respondent"]["identity_fields"] = ["postcode"]  # a banded field cannot identify anybody
    assert any("rule 5" in p for p in problems_of(raw))


def test_rule_5_a_canonical_name_is_used_once(raw: dict[str, Any]) -> None:
    raw["pii"]["fields"].append({"source_field": "zip", "canonical": "postcode", "action": "drop"})
    assert any("appears twice" in p for p in problems_of(raw))
    raw["pii"]["fields"].pop()
    raw["hidden_fields"]["postcode"] = "other"
    assert any("both a hidden field and a pii.fields canonical" in p for p in problems_of(raw))


def test_every_pii_field_becomes_a_pii_row_in_the_field_map() -> None:
    rows = derive_rows(load_survey_file(REAL_CONFIG))
    pii = {r["source_field_id"] for r in rows.field_map if r["role"] == "pii"}
    assert pii == {"panelist_id", "postcode"}
