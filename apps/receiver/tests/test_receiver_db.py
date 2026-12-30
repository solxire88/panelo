"""The receiver against a real Postgres: the migrated schema, the real insert statement, and the
`ingest_rw` grants. The test logs in as the superuser and drops to `ingest_rw` with SET ROLE for each
statement, so what runs is exactly what that role is allowed to do (insert only, no SELECT)."""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from receiver.app import create_app
from receiver.settings import Settings
from receiver.store import PostgresStore

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "contract" / "fixtures" / "formbricks"
FILES = sorted(FIXTURES.glob("*/*.json"))


@pytest.fixture
def client_factory(
    db: Engine, secrets_dir: Path, tmp_path: Path
) -> Callable[..., tuple[TestClient, PostgresStore]]:
    password_file = tmp_path / "pg_password"
    password_file.write_text(db.url.password or "", encoding="utf-8")

    def build(*, now: float, port: int | None = None) -> tuple[TestClient, PostgresStore]:
        settings = Settings(
            sources={"formbricks_main": "formbricks"},
            secrets_dir=secrets_dir,
            db_host=db.url.host or "127.0.0.1",
            db_port=port or db.url.port or 5432,
            db_name=db.url.database or "",
            db_user=db.url.username or "postgres",
            db_password_file=password_file,
        )
        store = PostgresStore(settings, set_role="ingest_rw")
        return TestClient(create_app(settings, store, clock=lambda: now)), store

    return build


def delivery(path: Path) -> tuple[dict[str, str], bytes, float]:
    record = json.loads(path.read_text(encoding="utf-8"))
    keep = ("content-type", "webhook-id", "webhook-timestamp", "webhook-signature", "user-agent")
    headers = {k: v for k, v in record["headers"].items() if k in keep}
    return headers, record["body"].encode(), float(record["headers"]["webhook-timestamp"])


def rows(db: Engine, sql: str) -> list[tuple]:  # type: ignore[type-arg]
    with db.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql)).all()]


@pytest.fixture(autouse=True)
def clean(db: Engine):  # type: ignore[no-untyped-def]
    yield
    with db.begin() as conn:
        conn.execute(
            text(
                "truncate raw.response_event, privacy.event_respondent, privacy.event_band, meta.ingest_rejection"
            )
        )


def test_recorded_deliveries_land_in_raw_exactly_as_received(db: Engine, client_factory) -> None:  # type: ignore[no-untyped-def]
    client, _ = client_factory(now=1_795_911_019.0)
    for path in FILES:
        headers, body, _ = delivery(path)
        response = client.post("/hooks/formbricks_main", content=body, headers=headers)
        assert response.status_code == 202, path
        assert response.json() == {"status": "accepted"}

    assert rows(db, "select count(*) from raw.response_event") == [(8,)]
    headers, body, _ = delivery(FILES[3])  # adult_smoker/04_response_finished
    (row,) = rows(
        db,
        "select source_system, source_instance, ingest_channel, source_survey_id, source_response_id,"
        " source_event_id, event_type, dedupe_key, payload_sha256, signature_status, pii_state,"
        " batch_id, http_headers, payload->'data'->'data'->>'panelist_id', received_at is not null,"
        f" source_event_at is not null from raw.response_event where source_event_id = '{headers['webhook-id']}'",
    )
    expected = json.loads(body)
    assert row[:5] == (
        "formbricks",
        "formbricks_main",
        "webhook",
        expected["data"]["surveyId"],
        expected["data"]["id"],
    )
    assert row[5:8] == (
        headers["webhook-id"],
        "responseFinished",
        f"formbricks:formbricks_main:{headers['webhook-id']}",
    )
    assert bytes(row[8]) == hashlib.sha256(body).digest()
    assert row[9:12] == ("valid", "plaintext", None)
    assert set(row[12]) == {"webhook-id", "webhook-timestamp", "content-type", "user-agent"}
    assert row[13] == "P-FR-000101"
    assert row[14:] == (True, True)
    event_types = rows(
        db, "select event_type, count(*) from raw.response_event group by 1 order by 1"
    )
    assert event_types == [("responseCreated", 2), ("responseFinished", 2), ("responseUpdated", 4)]


def test_a_retried_delivery_leaves_one_row_with_the_insert_only_role(
    db: Engine, client_factory
) -> None:  # type: ignore[no-untyped-def]
    client, _ = client_factory(now=1_795_911_019.0)
    headers, body, _ = delivery(FILES[0])
    answers = [
        client.post("/hooks/formbricks_main", content=body, headers=headers).json()["status"]
        for _ in range(3)
    ]
    assert answers == ["accepted", "duplicate", "duplicate"]
    assert rows(db, "select count(*) from raw.response_event") == [(1,)]


def test_a_bad_signature_writes_a_rejection_row_and_no_raw_row(db: Engine, client_factory) -> None:  # type: ignore[no-untyped-def]
    client, _ = client_factory(now=1_795_911_019.0)
    headers, body, _ = delivery(FILES[0])
    tampered = body.replace(b"accepted", b"declined")
    response = client.post("/hooks/formbricks_main", content=tampered, headers=headers)
    assert response.status_code == 401
    assert rows(db, "select count(*) from raw.response_event") == [(0,)]
    ((path, reason, sha, size, rejected_at),) = rows(
        db,
        "select path, reason, body_sha256, body_bytes, rejected_at from meta.ingest_rejection",
    )
    assert (path, reason, size) == ("/hooks/formbricks_main", "bad_signature", len(tampered))
    assert bytes(sha) == hashlib.sha256(tampered).digest()
    assert rejected_at is not None


def test_stale_and_oversized_requests_are_recorded_too(db: Engine, client_factory) -> None:  # type: ignore[no-untyped-def]
    client, _ = client_factory(now=1_795_911_019.0 + 3600)
    headers, body, _ = delivery(FILES[0])
    assert client.post("/hooks/formbricks_main", content=body, headers=headers).status_code == 401
    big = b"{" + b" " * (512 * 1024 + 10) + b"}"
    assert client.post("/hooks/formbricks_main", content=big, headers=headers).status_code == 413
    reasons = rows(db, "select reason, body_bytes from meta.ingest_rejection order by rejected_at")
    assert reasons == [("stale_timestamp", len(body)), ("body_too_large", len(big))]
    assert rows(db, "select count(*) from raw.response_event") == [(0,)]


def test_healthz_with_the_real_database(client_factory) -> None:  # type: ignore[no-untyped-def]
    client, _ = client_factory(now=0)
    assert client.get("/healthz").json() == {"ok": True, "problems": []}


def test_unreachable_database_is_503_and_the_source_can_retry(client_factory) -> None:  # type: ignore[no-untyped-def]
    client, _ = client_factory(now=1_795_911_019.0, port=1)
    headers, body, _ = delivery(FILES[0])
    assert client.post("/hooks/formbricks_main", content=body, headers=headers).status_code == 503
    health = client.get("/healthz")
    assert health.status_code == 503
    assert health.json()["problems"] == ["database_unavailable"]
