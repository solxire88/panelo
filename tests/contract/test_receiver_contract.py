"""The receiver against the recorded Formbricks deliveries (task 6 fixtures): every real delivery is
accepted, and each way of breaking one is refused with the right status and a rejection row."""

import json
from pathlib import Path

import pytest

from receiver.store import MemoryStore

FIXTURES = Path(__file__).parent / "fixtures" / "formbricks"
FILES = sorted(FIXTURES.glob("*/*.json"))
IDS = [f"{p.parent.name}/{p.stem}" for p in FILES]


def load(path: Path) -> tuple[dict[str, str], bytes, float]:
    record = json.loads(path.read_text(encoding="utf-8"))
    headers = {
        k: v
        for k, v in record["headers"].items()
        if k in ("content-type", "webhook-id", "webhook-timestamp", "webhook-signature")
    }
    return headers, record["body"].encode(), float(record["headers"]["webhook-timestamp"])


@pytest.fixture
def client(make_client):  # type: ignore[no-untyped-def]
    return make_client


@pytest.mark.parametrize("path", FILES, ids=IDS)
def test_every_recorded_delivery_is_accepted(path, make_client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    headers, body, signed_at = load(path)
    response = make_client(now=signed_at + 2).post(
        "/hooks/formbricks_main", content=body, headers=headers
    )
    assert response.status_code == 202
    assert response.json() == {"status": "accepted"}
    (event,) = store.events.values()
    expected = json.loads(body)
    assert event.event_type == expected["event"]
    assert event.source_response_id == expected["data"]["id"]
    assert event.source_survey_id == expected["data"]["surveyId"]
    assert event.source_event_id == headers["webhook-id"]
    assert event.dedupe_key == f"formbricks:formbricks_main:{headers['webhook-id']}"
    assert event.payload == expected
    assert store.rejections == []


@pytest.fixture
def one() -> tuple[dict[str, str], bytes, float]:
    return load(FIXTURES / "adult_smoker" / "04_response_finished.json")


def test_unsigned_request_is_401(one, make_client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    headers, body, signed_at = one
    bare = {"content-type": headers["content-type"]}
    response = make_client(now=signed_at).post("/hooks/formbricks_main", content=body, headers=bare)
    assert response.status_code == 401
    assert store.events == {}
    assert [r.reason for r in store.rejections] == ["missing_signature_headers"]


def test_bad_signature_is_401_and_recorded(one, make_client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    headers, body, signed_at = one
    tampered = body.replace(b"Like moderately", b"Like extremely!")
    assert tampered != body
    response = make_client(now=signed_at).post(
        "/hooks/formbricks_main", content=tampered, headers=headers
    )
    assert response.status_code == 401
    assert store.events == {}
    (rejection,) = store.rejections
    assert rejection.reason == "bad_signature"
    assert rejection.path == "/hooks/formbricks_main"
    assert rejection.body_bytes == len(tampered)
    assert rejection.body_sha256 is not None
    assert tampered not in repr(rejection).encode()  # the body itself is never stored


def test_stale_timestamp_is_401(one, make_client, store: MemoryStore) -> None:  # type: ignore[no-untyped-def]
    headers, body, signed_at = one
    for offset, expected in ((301, 401), (-301, 401), (299, 202), (-299, 202)):
        store.events.clear()
        response = make_client(now=signed_at + offset).post(
            "/hooks/formbricks_main", content=body, headers=headers
        )
        assert response.status_code == expected, offset
    assert {r.reason for r in store.rejections} == {"stale_timestamp"}


def test_oversized_body_is_413_before_any_signature_work(
    one, make_client, store: MemoryStore
) -> None:  # type: ignore[no-untyped-def]
    headers, _, signed_at = one
    big = b'{"x":"' + b"a" * (512 * 1024) + b'"}'
    response = make_client(now=signed_at).post(
        "/hooks/formbricks_main", content=big, headers=headers
    )
    assert response.status_code == 413
    assert store.events == {}
    (rejection,) = store.rejections
    assert rejection.reason == "body_too_large"
    assert rejection.body_bytes == len(big)


def test_body_exactly_at_the_limit_is_not_a_size_error(
    one, make_client, store: MemoryStore
) -> None:  # type: ignore[no-untyped-def]
    headers, _, signed_at = one
    body = b"x" * (512 * 1024)
    response = make_client(now=signed_at).post(
        "/hooks/formbricks_main", content=body, headers=headers
    )
    assert response.status_code == 401  # signature fails, but not the size check
    assert store.rejections[0].reason == "bad_signature"


def test_retry_of_the_same_delivery_is_accepted_but_stored_once(
    one, make_client, store: MemoryStore
) -> None:  # type: ignore[no-untyped-def]
    headers, body, signed_at = one
    client = make_client(now=signed_at)
    first = client.post("/hooks/formbricks_main", content=body, headers=headers)
    second = client.post("/hooks/formbricks_main", content=body, headers=headers)
    assert (first.status_code, first.json()["status"]) == (202, "accepted")
    assert (second.status_code, second.json()["status"]) == (202, "duplicate")
    assert len(store.events) == 1
