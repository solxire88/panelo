"""The age and consent decision (brief section 3.8, steps 1 to 4): a pure function of one response.

No database and no clock here, so every branch is tested directly. The rules, strictest first:

1. consent answered and not the consent value  -> FAIL, reason no_consent (this wins over underage)
2. age answered and an underage band            -> FAIL, reason underage
3. consent is the consent value and the age is answered and not underage -> PASS
4. anything else (not both answered)            -> PENDING (24 hours, then screener_incomplete)

Fail-closed on text the config does not know: an unrecognised consent answer is not explicit consent
(FAIL), and an unrecognised age answer cannot prove adulthood (it stays PENDING and then expires).
"""

from dataclasses import dataclass
from enum import StrEnum

from pipeline_common.config.models import Screener, SurveyConfig, normalize_label


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105 (not a password)
    NO_CONSENT = "no_consent"
    UNDERAGE = "underage"
    PENDING = "pending"


UNRECOGNISED = "<unrecognised>"  # an answer whose text matches no option of its question


@dataclass(frozen=True)
class Answers:
    """The consent and age answers of a response, as option keys (None = not answered)."""

    consent: str | None
    age: str | None


def option_key(config: SurveyConfig, question_key: str, answer_text: str | None) -> str | None:
    """Map the answer text to the option key of its question, via the config's option labels.

    None when nothing was answered (missing or blank); UNRECOGNISED when the text matches no option.
    """
    if answer_text is None or not str(answer_text).strip():
        return None
    question = config.question(question_key)
    wanted = normalize_label(str(answer_text))
    for key, labels in ((question.options if question else None) or {}).items():
        if wanted in {normalize_label(label) for label in labels}:
            return key
    return UNRECOGNISED


def decide(screener: Screener, answers: Answers) -> Verdict:
    if answers.consent is not None and answers.consent != screener.consent_value:
        return Verdict.NO_CONSENT
    if answers.age is not None and answers.age in screener.underage_values:
        return Verdict.UNDERAGE
    if (
        answers.consent == screener.consent_value
        and answers.age is not None
        and answers.age != UNRECOGNISED
    ):
        return Verdict.PASS
    return Verdict.PENDING
