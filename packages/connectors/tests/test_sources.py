from pathlib import Path

import pytest

from pipeline_common.config.models import ConfigError, load_survey_file
from pipeline_common.config.sources import load_sources
from pipeline_common.config.validate import validate_all

ROOT = Path(__file__).resolve().parents[3]


def test_the_example_source_files_are_valid() -> None:
    sources = load_sources(ROOT / "config" / "sources" / "examples")
    assert set(sources) == {"limesurvey_main", "formbricks_main", "google_forms_main"}


def test_the_example_survey_is_valid_next_to_the_real_one() -> None:
    files = [ROOT / "config" / "surveys" / "cig_product_test_q1.yml",
             ROOT / "config" / "examples" / "limesurvey_ihut.yml"]  # fmt: skip
    configs = {f.name: load_survey_file(f) for f in files}
    assert validate_all(configs) == []


def test_a_source_without_its_secret_name_is_refused_by_file_and_field(tmp_path: Path) -> None:
    (tmp_path / "ls.yml").write_text("instance: ls\nsystem: limesurvey\nbase_url: x\n")
    with pytest.raises(ConfigError, match="username, password_secret"):
        load_sources(tmp_path)


def test_no_directory_means_nothing_to_pull(tmp_path: Path) -> None:
    assert load_sources(tmp_path / "missing") == {}
