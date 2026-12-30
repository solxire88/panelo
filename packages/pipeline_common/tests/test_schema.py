"""The JSON Schema is up to date and accepts exactly the files the loader accepts, for the cases that matter."""

import datetime
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from pipeline_common.config.cli import read_directory
from pipeline_common.config.models import ConfigError, load_survey_file
from pipeline_common.config.schema import rendered
from pipeline_common.config.validate import validate_one

ROOT = Path(__file__).resolve().parents[3]
FILES = [
    ROOT / "config" / "surveys" / "cig_product_test_q1.yml",
    ROOT / "config" / "examples" / "limesurvey_ihut.yml",
    ROOT / "config" / "surveys" / "_template.yml",
]


def as_json(value: Any) -> Any:
    """YAML reads unquoted dates as dates and integer keys as integers; JSON has neither."""
    if isinstance(value, dict):
        return {str(k): as_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [as_json(v) for v in value]
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value


def test_the_committed_schema_is_current() -> None:
    committed = (ROOT / "config" / "schema" / "survey.schema.json").read_text(encoding="utf-8")
    assert committed == rendered(), "run `make config-schema`"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_real_files_match_the_schema(path: Path) -> None:
    document = as_json(yaml.safe_load(path.read_text(encoding="utf-8")))
    errors = list(Draft202012Validator(json.loads(rendered())).iter_errors(document))
    assert errors == []


def test_the_schema_refuses_a_misspelled_key() -> None:
    document = as_json(yaml.safe_load(FILES[1].read_text(encoding="utf-8")))
    document["study"]["prodcuts"] = {}
    assert list(Draft202012Validator(json.loads(rendered())).iter_errors(document))


def test_a_duplicated_yaml_key_is_refused(tmp_path: Path) -> None:
    text = FILES[1].read_text(encoding="utf-8").replace('"B34":', '"A12":')
    (tmp_path / "s.yml").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="'A12' appears twice"):
        load_survey_file(tmp_path / "s.yml")


def test_two_products_need_a_product_code_field(tmp_path: Path) -> None:
    text = FILES[1].read_text(encoding="utf-8").replace("  product_code: PROD\n", "")
    (tmp_path / "s.yml").write_text(text, encoding="utf-8")
    assert any("rule 11" in p for p in validate_one(load_survey_file(tmp_path / "s.yml")))


def test_the_template_is_a_valid_survey_and_is_not_loaded(tmp_path: Path) -> None:
    template = ROOT / "config" / "surveys" / "_template.yml"
    assert validate_one(load_survey_file(template)) == []
    assert "_template.yml" not in read_directory(template.parent)
