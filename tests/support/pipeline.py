"""Drive the real pipeline from a test: generate respondents, deliver them through the receiver code,
load the survey config as transform_rw, and run dbt as transform_rw."""

import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from generator.payload import PayloadBuilder, truth_record
from generator.quality import add_expected_flags
from generator.sampling import Sampler
from generator.sender import signed_request
from pipeline_common.config.loader import load_configs
from pipeline_common.config.models import SurveyConfig, load_survey_file
from privacy.gate import GateReport, screen
from privacy.pseudonym import HmacKey
from privacy.redact import Redactor
from receiver.app import create_app
from receiver.settings import Settings
from receiver.store import PostgresStore

ROOT = Path(__file__).resolve().parents[2]
TRANSFORM = ROOT / "transform"
CONFIG = ROOT / "config" / "surveys" / "cig_product_test_q1.yml"
SURVEY_ID = "cb819f704fbb3c415d92b2f67"  # the id the generator uses (listed in the config)
NUMERIC = {  # question key -> the truth-line field that holds its numeric value
    "overall_liking": "liking",
    "strength_jar": "jar",
    "purchase_intent": "purchase_intent",
}


def load_config(db: Engine, config: SurveyConfig | None = None) -> None:
    """Load a survey config the way production does: as transform_rw."""
    engine = create_engine(db.url, connect_args={"options": "-c role=transform_rw"})
    try:
        load_configs(engine, {"s.yml": config or load_survey_file(CONFIG)})
    finally:
        engine.dispose()


# a fixed key for tests only: 32 bytes as 64 hex characters
TEST_HMAC_HEX = "5f" * 32
TEST_HMAC_KEY = HmacKey(version=1, secret=bytes.fromhex(TEST_HMAC_HEX))
REDACTOR = Redactor()  # one per test session: loading the language models takes seconds


def run_gate(
    db: Engine, *, now: datetime | None = None, key: HmacKey | None = TEST_HMAC_KEY
) -> GateReport:
    """The age and consent gate, as privacy_admin (an operator login that SETs the role)."""
    engine = create_engine(db.url, connect_args={"options": "-c role=privacy_admin"})
    try:
        return screen(engine, key, now=now, redactor=REDACTOR)
    finally:
        engine.dispose()


@contextmanager
def privacy_engine(db: Engine) -> Iterator[Engine]:
    """A connection acting as privacy_admin, as the erasure and gate jobs do."""
    engine = create_engine(db.url, connect_args={"options": "-c role=privacy_admin"})
    try:
        yield engine
    finally:
        engine.dispose()


def send_batch(
    db: Engine,
    secrets_dir: Path,
    tmp_path: Path,
    *,
    seed: int,
    count: int,
    defects: frozenset[str] = frozenset(),
    scenarios: frozenset[str] = frozenset(),
    start: str | None = None,
    span_days: float | None = None,
) -> list[dict[str, Any]]:
    """Generate `count` responses and deliver them through the receiver; return the truth lines."""
    password_file = tmp_path / "pg_password"
    password_file.write_text(db.url.password or "", encoding="utf-8")
    settings = Settings(
        sources={"formbricks_main": "formbricks"},
        secrets_dir=secrets_dir,
        db_host=db.url.host or "127.0.0.1",
        db_port=db.url.port or 5432,
        db_name=db.url.database or "",
        db_user=db.url.username or "postgres",
        db_password_file=password_file,
        rate_per_second=0,  # an in-process loop is far faster than the production limit
    )
    client = TestClient(create_app(settings, PostgresStore(settings, set_role="ingest_rw")))
    secret = (secrets_dir / "formbricks_main_webhook_secret").read_text(encoding="utf-8").strip()
    sampler = Sampler(seed, defects=defects, scenarios=scenarios)
    # simulated time starts in the past so a burst never carries timestamps ahead of the real clock (R020)
    gap = span_days * 86400 / count if span_days else 7
    begin = (
        datetime.fromisoformat(start)
        if start
        else datetime.now(UTC) - timedelta(seconds=count * gap + 600)
    )
    builder = PayloadBuilder(seed, begin, gap_seconds=gap)
    truth = []
    people = []
    for index in range(count):
        person = sampler.respondent(index)
        people.append(person)
        events = builder.events(person)
        truth.append(truth_record(person, events, builder.survey_id))
        for event in events:
            request = signed_request(event, secret)
            response = client.post(
                "/hooks/formbricks_main", content=request.body.encode(), headers=request.headers
            )
            assert response.status_code == 202, response.text
    add_expected_flags(people, truth)
    return truth


def dbt_env(db: Engine, tmp_path: Path) -> dict[str, str]:
    """The DBT_* variables transform/profiles.yml reads, pointing at a test database."""
    return {
        "DBT_PROFILES_DIR": str(TRANSFORM),
        "DBT_HOST": db.url.host or "127.0.0.1",
        "DBT_PORT": str(db.url.port or 5432),
        "DBT_DBNAME": db.url.database or "",
        "DBT_USER": db.url.username or "postgres",
        "DBT_PASSWORD": db.url.password or "",
        "DBT_ROLE": "transform_rw",
        "DBT_TARGET_PATH": str(tmp_path / "target"),
        "DBT_LOG_PATH": str(tmp_path / "logs"),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }


def dbt(db: Engine, tmp_path: Path, *args: str) -> str:
    """Run dbt. A build or run is preceded by the gate, exactly as in the transform_15min job: dbt only
    reads events the gate has screened."""
    if args and args[0] in ("build", "run"):
        run_gate(db)
    binary = Path(sys.executable).parent / "dbt"
    result = subprocess.run(  # noqa: S603 (our own dbt binary, fixed arguments)
        [str(binary), *args, "--project-dir", str(TRANSFORM), "--no-use-colors"],
        env={**os.environ, **dbt_env(db, tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"dbt {' '.join(args)} failed:\n{result.stdout[-4000:]}"
    return result.stdout


def rows(db: Engine, sql: str) -> list[tuple[Any, ...]]:
    with db.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql)).all()]


def expected_question_counts(truth: list[dict[str, Any]]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for line in truth:
        counts["consent"] += 1
        if line["age_band"]:
            counts["age_band"] += 1
            counts["smoker_type"] += 1
        if line["liking"] is not None:
            counts["overall_liking"] += 1
            counts["strength_jar"] += 1
            counts["purchase_intent"] += 1
        for key in line.get("attributes", {}):
            counts[f"{key}_liking"] += 1
        # free-text comments are not facts (they wait for redaction), so they are not counted here
    return counts


def fact_counts(db: Engine) -> Counter[str]:
    return Counter(dict(rows(db, "select question_key, count(*) from core.fact_answer group by 1")))


def numeric_distribution(db: Engine, question_key: str) -> Counter[int]:
    return Counter(
        {
            int(value): n
            for value, n in rows(
                db,
                "select answer_value_numeric, count(*) from core.fact_answer "
                f"where question_key = '{question_key}' group by 1",
            )
        }
    )


def insert_event(
    db: Engine,
    *,
    key: str,
    response_id: str,
    survey_id: str,
    created_at: str,
    updated_at: str,
    answers: dict[str, str],
    finished: bool = True,
    event: str = "responseFinished",
) -> None:
    """A raw event written directly (as the superuser), for cases the generator never produces."""
    payload = {
        "event": event,
        "data": {
            "id": response_id,
            "surveyId": survey_id,
            "finished": finished,
            "createdAt": created_at,
            "updatedAt": updated_at,
            "language": "en",
            "meta": {"userAgent": {"device": "desktop"}},
            "data": answers,
        },
    }
    with db.begin() as conn:
        conn.execute(
            text(
                """
                insert into raw.response_event
                  (source_system, source_instance, ingest_channel, source_survey_id, source_response_id,
                   source_event_id, event_type, dedupe_key, source_event_at, payload, payload_sha256,
                   signature_status)
                values ('formbricks', 'formbricks_main', 'webhook', :survey, :response, :key, :event,
                        :dedupe, :at, cast(:payload as jsonb), '\\x00', 'valid')
                """
            ),
            {
                "survey": survey_id,
                "response": response_id,
                "key": key,
                "event": event,
                "dedupe": f"formbricks:formbricks_main:{key}",
                "at": updated_at,
                "payload": json.dumps(payload),
            },
        )
