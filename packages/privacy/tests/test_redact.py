"""Presidio redaction on a labelled French and English comment set (brief P2: recall at least 0.90)."""

import pytest
from tests.support.redaction_set import KINDS, Comment, make_comments

from privacy.redact import Redactor

MINIMUM_RECALL = 0.90


@pytest.fixture(scope="module")
def redactor() -> Redactor:
    return Redactor()


@pytest.fixture(scope="module")
def comments() -> list[Comment]:
    return make_comments(100)


def test_the_set_has_enough_of_each_kind(comments: list[Comment]) -> None:
    assert len(comments) == 100
    assert {c.language for c in comments} == {"fr", "en"}
    assert sum(1 for c in comments if c.secrets) >= 70
    assert len(KINDS) == 5


def test_recall_on_seeded_names_emails_and_phones(
    redactor: Redactor, comments: list[Comment]
) -> None:
    seeded = survived = 0
    missed: list[str] = []
    for comment in comments:
        redacted = redactor.redact(comment.text).text
        for value in comment.secrets:
            seeded += 1
            if value in redacted:
                survived += 1
                missed.append(value)
    recall = 1 - survived / seeded
    print(f"seeded={seeded} survived={survived} recall={recall:.3f} missed={missed}")
    assert recall >= MINIMUM_RECALL, f"recall {recall:.2f}; kept: {missed}"


@pytest.mark.parametrize("kind", ["email", "phone"])
def test_emails_and_phones_are_all_caught(
    redactor: Redactor, comments: list[Comment], kind: str
) -> None:
    """Pattern-based findings are exact: unlike names, none may slip through."""
    for comment in comments:
        for value in comment.secrets:
            looks_like = (
                ("@" in value) if kind == "email" else (value[0] in "+0" and "@" not in value)
            )
            if looks_like:
                assert value not in redactor.redact(comment.text).text, comment.text


def test_clean_comments_are_left_alone(redactor: Redactor, comments: list[Comment]) -> None:
    clean = [c for c in comments if not c.secrets]
    unchanged = sum(redactor.redact(c.text).text == c.text for c in clean)
    assert unchanged / len(clean) >= 0.95, "ordinary words about taste are being redacted"


def test_counts_and_placeholders(redactor: Redactor) -> None:
    result = redactor.redact("Écrivez-moi à jean.dupont@orange.fr ou au 06 12 34 56 78, merci.")
    assert "<EMAIL_ADDRESS>" in result.text
    assert "<PHONE_NUMBER>" in result.text
    assert result.counts["EMAIL_ADDRESS"] == 1
    assert result.counts["PHONE_NUMBER"] == 1
    assert "jean.dupont" not in result.text


def test_order_numbers_are_redacted(redactor: Redactor) -> None:
    result = redactor.redact("Ma commande A1234567 n'est pas arrivée, order #FR-998877 aussi.")
    assert "A1234567" not in result.text
    assert "FR-998877" not in result.text
    assert result.counts["ORDER_NUMBER"] == 2


def test_blank_text_is_returned_as_is(redactor: Redactor) -> None:
    assert redactor.redact("   ").text == "   "
    assert redactor.redact("").counts == {}
