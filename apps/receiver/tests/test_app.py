import base64
import hashlib
import hmac
import json
import logging
from pathlib import Path

import pytest

from receiver.store import MemoryStore

SECRET = "whsec_" + base64.b64encode(b"unit-test-secret-unit-test-secret").decode()
NOW = 1_800_000_000


def sign(
    body: bytes, *, secret: str = SECRET, webhook_id: str = "evt_1", timestamp: int = NOW
) -> dict[str, str]:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    mac = hmac.new(key, f"{webhook_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()
    return {
        "content-type": "application/json",
        "webhook-id": webhook_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": "v1," + base64.b64encode(mac).decode(),
    }


def envelope(**changes: object) -> bytes:
    data = {
        "id": "resp1",
        "surveyId": "survey1",
        "updatedAt": "2026-01-01T10:00:00.000Z",
        "data": {},
    }
    body = {"event": "responseCreated", "data": data}
    body.update(changes)  # type: ignore[arg-type]
    return json.dumps(body).encode()


@pytest.fixture
def client(make_client, secrets_dir: Path):  # type: ignore[no-untyped-def]
    (secrets_dir / "formbricks_main_webhook_secret").write_text(SECRET, encoding="utf-8")
    return make_client(now=NOW)


def post(
    client, body: bytes, headers: dict[str, str] | None = None, instance: str = "formbricks_main"
):  # type: ignore[no-untyped-def]
    return client.post(
        f"/hooks/{instance}", content=body, headers=sign(body) if headers is None else headers
    )


def test_accepts_a_valid_event_and_stores_the_envelope(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    response = post(client, body)
    assert response.status_code == 202
    (event,) = store.events.values()
    assert (event.source_survey_id, event.source_response_id) == ("survey1", "resp1")
    assert event.source_event_at is not None
    assert event.payload_sha256 == hashlib.sha256(body).digest()
    assert event.source_system == "formbricks"


def test_only_allowlisted_headers_are_kept_and_never_the_signature(
    client, store: MemoryStore
) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    headers = {
        **sign(body),
        "authorization": "Bearer should-not-be-kept",
        "x-evil": "1",
        "user-agent": "node",
    }
    post(client, body, headers)
    (event,) = store.events.values()
    assert set(event.http_headers) == {
        "webhook-id",
        "webhook-timestamp",
        "content-type",
        "user-agent",
    }


def test_unknown_instance_is_404_and_not_recorded(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    assert post(client, envelope(), instance="nope").status_code == 404
    assert store.rejections == []
    assert store.events == {}


def test_response_carries_a_request_id(client) -> None:  # type: ignore[no-untyped-def]
    assert len(post(client, envelope()).headers["x-request-id"]) == 16


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[1, 2]",
        b'{"event":"responseCreated"}',
        b'{"event":1,"data":{}}',
        b'{"event":"x","data":{"id":"r"}}',
        b'{"event":"x","data":{"surveyId":"s","id":5}}',
    ],
)
def test_signed_but_malformed_envelope_is_400_and_recorded(
    client, store: MemoryStore, body: bytes
) -> None:  # type: ignore[no-untyped-def]
    assert post(client, body).status_code == 400
    assert [r.reason for r in store.rejections] == ["malformed_envelope"]
    assert store.events == {}


def test_unparseable_source_timestamp_is_not_fatal(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    body = envelope(data={"id": "r", "surveyId": "s", "updatedAt": "yesterday-ish"})
    assert post(client, body).status_code == 202
    assert next(iter(store.events.values())).source_event_at is None


def test_non_integer_timestamp_is_401(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    headers = {**sign(body), "webhook-timestamp": "12:00"}
    assert post(client, body, headers).status_code == 401
    assert store.rejections[0].reason == "bad_timestamp"


def test_any_v1_entry_may_match_for_secret_rotation(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    good = sign(body)["webhook-signature"]
    other = sign(
        body, secret="whsec_" + base64.b64encode(b"another-secret-another-secret-12").decode()
    )
    headers = {**sign(body), "webhook-signature": f"{other['webhook-signature']} {good}"}
    assert post(client, body, headers).status_code == 202


@pytest.mark.parametrize("prefix", ["v2,", "v1a,", ""])
def test_only_v1_signatures_count(client, prefix: str) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    headers = sign(body)
    headers["webhook-signature"] = prefix + headers["webhook-signature"].removeprefix("v1,")
    assert post(client, body, headers).status_code == 401


def test_signature_from_another_secret_is_rejected(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    forged = sign(
        body, secret="whsec_" + base64.b64encode(b"attacker-attacker-attacker-1234").decode()
    )
    assert post(client, body, forged).status_code == 401
    assert store.rejections[0].reason == "bad_signature"


def test_signature_binds_the_webhook_id_and_timestamp(client) -> None:  # type: ignore[no-untyped-def]
    body = envelope()
    assert post(client, body, {**sign(body), "webhook-id": "evt_other"}).status_code == 401
    assert post(client, body, {**sign(body), "webhook-timestamp": str(NOW + 1)}).status_code == 401


def test_body_over_the_limit_without_content_length_is_still_413(
    client, store: MemoryStore
) -> None:  # type: ignore[no-untyped-def]
    def chunks():  # type: ignore[no-untyped-def]
        for _ in range(9):
            yield b"a" * (64 * 1024)  # 576 KB sent chunked, so no content-length header

    response = client.post("/hooks/formbricks_main", content=chunks(), headers=sign(b""))
    assert response.status_code == 413
    assert store.rejections[0].reason == "body_too_large"


# ---------------------------------------------------------------- fail closed


@pytest.mark.parametrize("content", [None, "", "   \n", "whsec_!!!not-base64!!!"])
def test_missing_empty_or_malformed_secret_fails_closed(
    make_client, secrets_dir: Path, store: MemoryStore, content: str | None
) -> None:
    path = secrets_dir / "formbricks_main_webhook_secret"
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8")
    body = envelope()
    response = make_client(now=NOW).post("/hooks/formbricks_main", content=body, headers=sign(body))
    assert response.status_code == 503
    assert store.events == {}


def test_database_down_is_503_so_the_source_retries(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    store.available = False
    assert post(client, envelope()).status_code == 503
    store.available = True
    assert post(client, envelope()).status_code == 202


def test_a_rejection_that_cannot_be_recorded_still_answers_401(client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    store.available = False
    body = envelope()
    assert post(client, body, {**sign(body), "webhook-signature": "v1,AAAA"}).status_code == 401


# ---------------------------------------------------------------- health


def test_healthz_ok(client) -> None:  # type: ignore[no-untyped-def]
    response = client.get("/healthz")
    assert (response.status_code, response.json()) == (200, {"ok": True, "problems": []})


def test_healthz_reports_missing_secret_and_database(
    make_client, secrets_dir: Path, store: MemoryStore
) -> None:
    (secrets_dir / "formbricks_main_webhook_secret").unlink()
    store.available = False
    response = make_client().get("/healthz")
    assert response.status_code == 503
    assert set(response.json()["problems"]) == {
        "secret_missing:formbricks_main",
        "database_unavailable",
    }


def test_api_docs_are_not_exposed(client) -> None:  # type: ignore[no-untyped-def]
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# ---------------------------------------------------------------- rate limit and logs


def test_rate_limit_is_per_instance_path(
    make_client, secrets_dir: Path, store: MemoryStore
) -> None:
    (secrets_dir / "formbricks_main_webhook_secret").write_text(SECRET, encoding="utf-8")
    client = make_client(now=NOW, rate_per_second=3.0)
    codes = [
        post(client, envelope(), {**sign(envelope(), webhook_id=f"e{i}")}).status_code
        for i in range(6)
    ]
    assert codes[:3] == [202, 202, 202]
    assert 429 in codes[3:]
    assert client.get("/healthz").status_code == 200  # other routes are not limited


def test_logs_never_contain_bodies_or_secrets(client, caplog: pytest.LogCaptureFixture) -> None:  # type: ignore[no-untyped-def]
    marker = "SENSITIVE-ANSWER-0612345678"
    body = envelope(data={"id": "r", "surveyId": "s", "data": {"comment": marker}})
    with caplog.at_level(logging.DEBUG):
        post(client, body)
        post(client, body.replace(marker.encode(), b"tampered"), sign(body))
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "request_id=" in text
    assert marker not in text
    assert SECRET not in text
    assert SECRET.removeprefix("whsec_") not in text
