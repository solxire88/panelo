"""SC9: no email, phone number or IBAN in core or the marts, even when respondents write them in comments.

Free text is held out of the core layer until redaction exists. The scan reads every text-like column of core,
marts and quarantine; a guard checks the same scan does find the planted values in the layers that still hold
free text, so a silent scan cannot pass.
"""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import SURVEY_ID, dbt, insert_event, load_config, rows, send_batch

pytestmark = pytest.mark.db

EMAIL = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
PHONE = r"(?:\+33|0033|0)[ .-]?[1-9](?:[ .-]?[0-9]{2}){4}"
IBAN = r"[A-Z]{2}[0-9]{2}(?: ?[0-9A-Z]{4}){3,7}(?: ?[0-9A-Z]{1,4})?"
# A phone number or IBAN is a token on its own: anchored so a run of digits inside a hex hash (a respondent
# key, a response key) is not mistaken for one.
BOUNDARY_BEFORE = r"(?<![A-Za-z0-9])"
BOUNDARY_AFTER = r"(?![A-Za-z0-9])"
PII = f"({EMAIL})|{BOUNDARY_BEFORE}({PHONE}|{IBAN}){BOUNDARY_AFTER}"

COMMENTS = {
    "pii-email": "Write to ana.martin@example.com about the pack",
    "pii-phone": "Call me on 06 12 34 56 78 after 6pm",
    "pii-phone-intl": "My number is +33 6 12 34 56 78",
    "pii-iban": "Refund to FR76 3000 6000 0112 3456 7890 189 please",
}
BASE = {
    "consent": "accepted", "age_band": "35-44", "panel_source": "panel_fr_a",
    "sample_cell": "daily_35_54", "product_code": "384", "overall_liking": "Like moderately",
}  # fmt: skip


def scan(db: Engine, schemas: tuple[str, ...]) -> list[str]:
    """Every (schema.table.column) of the given schemas whose text matches an email, phone or IBAN."""
    hits: list[str] = []
    columns = rows(
        db,
        "select table_schema, table_name, column_name from information_schema.columns "
        "where table_schema = any(array[" + ",".join(f"'{s}'" for s in schemas) + "]) "
        "and data_type in ('text', 'character varying', 'jsonb', 'json')",
    )
    assert len(columns) > 5  # the scan really looked at columns
    for schema, table, column in columns:
        found = rows(
            db, f'select count(*) from {schema}."{table}" where "{column}"::text ~ \'{PII}\''
        )
        if found[0][0]:
            hits.append(f"{schema}.{table}.{column}")
    return hits


def test_the_scan_patterns_ignore_hex_hashes_but_find_numbers_inside_a_sentence() -> None:
    assert not re.search(
        PII, "5f5f5f5f06123456785f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f"
    )  # inside a hash
    assert re.search(PII, "key 06 12 34 56 78.")
    assert re.search(PII, "IBAN FR76 3000 6000 0112 3456 7890 189.")


def test_the_scan_patterns_match_what_they_should_and_not_ordinary_text() -> None:
    for text in COMMENTS.values():
        assert re.search(PII, text), text
    for ordinary in (
        "Smooth taste, a bit light.",
        "Doux et agréable, je le rachèterais.",
        "P-FR-000101",
        "2026-03-01T10:00:00.000Z",
    ):
        assert not re.search(PII, ordinary), ordinary


def test_sc9_no_email_phone_or_iban_reaches_core_marts_or_quarantine(
    fresh_db: Engine, secrets_dir: Path, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=61, count=60)
    now = datetime.now(UTC)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for name, comment in COMMENTS.items():
        insert_event(
            db, key=name, response_id=name, survey_id=SURVEY_ID, created_at=stamp, updated_at=stamp,
            answers={**BASE, "comment": comment},
        )  # fmt: skip
    dbt(db, tmp_path, "build")

    # the planted personal data did arrive, and is still in the layers that hold free text ...
    guard = scan(db, ("staging", "intermediate"))
    assert guard, "the scan found nothing in staging or intermediate: it cannot be trusted"
    # ... but there is none in core, the marts or the quarantine list
    assert scan(db, ("core", "marts", "quarantine")) == []
    # and the commenting respondents' ratings are still analysed
    assert rows(
        db,
        "select count(*) from core.fact_answer a join core.fact_response r using (response_key) "
        "where r.source_response_id like 'pii-%' and a.question_key = 'overall_liking'",
    ) == [(len(COMMENTS),)]
    assert rows(
        db, "select count(*) from core.fact_answer where question_key = 'improvement_comment'"
    ) == [(0,)]
    # the comments themselves are in core, but only in redacted form (and the scan above covered them)
    redacted = dict(
        rows(
            db,
            "select r.source_response_id, t.answer_text from core.fact_answer_text t "
            "join core.fact_response r using (response_key) where r.source_response_id like 'pii-%'",
        )
    )
    assert set(redacted) == set(COMMENTS)
    assert "<EMAIL_ADDRESS>" in redacted["pii-email"]
    assert redacted["pii-phone"].count("<PHONE_NUMBER>") == 1
    assert "<PHONE_NUMBER>" in redacted["pii-phone-intl"]
    assert "<IBAN_CODE>" in redacted["pii-iban"]
    assert "about the pack" in redacted["pii-email"]  # the rest of the comment is kept
    # one redaction row per planted comment, in a table that bi_ro cannot read
    assert rows(
        db,
        "select count(*) from privacy.text_redaction where source_response_id like 'pii-%'",
    ) == [(len(COMMENTS),)]
