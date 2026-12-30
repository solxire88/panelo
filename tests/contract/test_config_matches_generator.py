"""The survey config and the synthetic generator describe the same survey; they must not drift.

Every answer label the generator can send (English and French) must be in the config, with the value
the generator reports in its ground truth, and every field id the generator uses must be mapped.
"""

from datetime import UTC, datetime
from pathlib import Path

from generator import scales
from generator.payload import PayloadBuilder
from generator.sampling import SURVEY_KEY
from pipeline_common.config.loader import derive_rows, scale_key
from pipeline_common.config.models import load_survey_file, normalize_label

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_survey_file(ROOT / "config" / "surveys" / "cig_product_test_q1.yml")
ROWS = derive_rows(CONFIG)
LABELS = {(r["scale_key"], r["label"]): r["value"] for r in ROWS.scale_labels}

SCALES = {
    "hedonic_9": scales.LIKING,
    "jar_strength_5": scales.JAR,
    "pi_5": scales.PURCHASE_INTENT,
}


def test_the_config_is_for_the_generators_survey() -> None:
    assert CONFIG.survey_key == SURVEY_KEY
    assert PayloadBuilder(1, datetime.now(UTC)).survey_id in CONFIG.source.survey_ids


def test_every_generator_label_is_in_the_config_with_the_same_value() -> None:
    for name, options in SCALES.items():
        for option in options:
            for language in ("en", "fr"):
                key = (scale_key(SURVEY_KEY, name), normalize_label(option.label(language)))
                assert LABELS.get(key) == option.value, (name, language, option)


def test_every_generator_field_is_mapped_and_nothing_else_is() -> None:
    sent = set(scales.ELEMENT_IDS) | set(scales.HIDDEN_FIELD_IDS)
    mapped = {r["source_field_id"] for r in ROWS.field_map}
    # the generator's element for the strength question is "jar_strength"; the config calls it strength_jar
    assert sent - {"jar_strength"} <= mapped
    assert "jar_strength" in mapped or "strength_jar" in mapped
    # the quality scenario (--defects quality) also sends an attribute grid and a honeypot
    quality_only = {
        "website",
        "attr_taste",
        "attr_taste_liking",  # the same question after the 2026-02-01 rename
        "attr_aftertaste",
        "attr_smoothness",
        "attr_aroma",
        "jar_aftertaste",  # --scenario rename
    }
    assert mapped <= sent | {"jar_strength", "comment"} | quality_only


def test_choice_options_cover_what_the_generator_sends() -> None:
    questions = {q.key: q for q in CONFIG.questions}
    for key, items in (("age_band", scales.AGE_BANDS), ("smoker_type", scales.SMOKER_TYPES)):
        accepted = {
            normalize_label(label)
            for labels in (questions[key].options or {}).values()
            for label in labels
        }
        for option in items:
            for language in ("en", "fr"):
                assert normalize_label(option.label(language)) in accepted, (key, language, option)
