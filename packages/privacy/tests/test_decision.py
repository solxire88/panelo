"""The age and consent decision, branch by branch (brief section 3.8)."""

from pathlib import Path

import pytest
import yaml

from pipeline_common.config.models import Screener, SurveyConfig, parse_survey
from privacy.decision import UNRECOGNISED, Answers, Verdict, decide, option_key

ROOT = Path(__file__).resolve().parents[3]
CONFIG: SurveyConfig = parse_survey(
    yaml.safe_load(
        (ROOT / "config" / "surveys" / "cig_product_test_q1.yml").read_text(encoding="utf-8")
    )
)
SCREENER = Screener(
    consent_field="consent",
    consent_value="accepted",
    age_field="age_band",
    underage_values=["under_18"],
)
YES, NO = "accepted", "dismissed"


@pytest.mark.parametrize(
    ("consent", "age", "verdict"),
    [
        (YES, "25_34", Verdict.PASS),
        (YES, "55_plus", Verdict.PASS),
        (YES, "under_18", Verdict.UNDERAGE),
        (NO, "25_34", Verdict.NO_CONSENT),
        (NO, "under_18", Verdict.NO_CONSENT),  # no_consent wins over underage
        (NO, None, Verdict.NO_CONSENT),  # a refusal ends it at once, whatever else is missing
        (None, "under_18", Verdict.UNDERAGE),  # a minor needs no consent answer
        (YES, None, Verdict.PENDING),  # not both answered
        (None, "25_34", Verdict.PENDING),
        (None, None, Verdict.PENDING),
    ],
)
def test_the_verdict_for_every_combination(
    consent: str | None, age: str | None, verdict: Verdict
) -> None:
    assert decide(SCREENER, Answers(consent, age)) is verdict


def test_unrecognised_text_fails_closed() -> None:
    # not explicit consent: refused
    assert decide(SCREENER, Answers(UNRECOGNISED, "25_34")) is Verdict.NO_CONSENT
    # cannot prove adulthood: it waits, then expires
    assert decide(SCREENER, Answers(YES, UNRECOGNISED)) is Verdict.PENDING


def test_several_underage_bands_all_fail() -> None:
    screener = SCREENER.model_copy(update={"underage_values": ["under_18", "18_24"]})
    assert decide(screener, Answers(YES, "18_24")) is Verdict.UNDERAGE
    assert decide(screener, Answers(YES, "25_34")) is Verdict.PASS


@pytest.mark.parametrize(
    ("question", "text", "expected"),
    [
        ("consent", "accepted", "accepted"),
        ("consent", "  ACCEPTED ", "accepted"),
        ("consent", "dismissed", "dismissed"),
        ("age_band", "Under 18", "under_18"),
        ("age_band", "Moins de 18 ans", "under_18"),  # French label
        ("age_band", "35-44", "35_44"),
        ("age_band", "35-44 ans", "35_44"),
        ("age_band", "forty", UNRECOGNISED),
        ("age_band", "", None),
        ("age_band", "   ", None),
        ("age_band", None, None),
        ("no_such_question", "x", UNRECOGNISED),
    ],
)
def test_answer_text_maps_to_an_option_key_in_any_language(
    question: str, text: str | None, expected: str | None
) -> None:
    assert option_key(CONFIG, question, text) == expected
