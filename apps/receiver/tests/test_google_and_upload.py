"""Google Forms push (signature, required ids, envelope) and CSV/Excel intake."""

import hashlib
import hmac
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from receiver.app import create_app
from receiver.settings import Settings
from receiver.store import MemoryStore

NOW = 1_800_000_000.0
SECRET = "shared-secret-for-tests"  # noqa: S105
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def client(tmp_path: Path, store: MemoryStore) -> TestClient:
    secrets = tmp_path / "s"
    secrets.mkdir()
    (secrets / "google_forms_main_webhook_secret").write_text(SECRET)
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "file_main.yml").write_text(
        "instance: file_main\nsystem: file\ncolumns: {response_id: RespID, submitted_at: When}\n"
    )
    settings = Settings(
        sources={"google_forms_main": "google_forms", "file_main": "file"},
        secrets_dir=secrets,
        sources_dir=sources,
        max_upload_bytes=65536,
    )
    return TestClient(create_app(settings, store, clock=lambda: NOW))


def submission(**overrides: object) -> bytes:
    payload = {
        "formId": "form1", "responseId": "r1", "eventId": "e1",
        "submittedAt": "2027-01-15T10:00:00.000Z",
        "answers": {"Consent": "Oui, j'accepte", "Comment": ""},
    }  # fmt: skip
    payload.update(overrides)
    return json.dumps({k: v for k, v in payload.items() if v is not None}).encode()


def signed(body: bytes, secret: str = SECRET, at: float = NOW) -> dict[str, str]:
    stamp = str(int(at))
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return {"x-timestamp": stamp, "x-signature": f"sha256={digest}"}


def test_a_signed_submission_is_stored_once_in_the_common_envelope(
    client: TestClient, store: MemoryStore
) -> None:
    body = submission()
    for expected in ("accepted", "duplicate"):
        response = client.post("/hooks/google_forms_main", content=body, headers=signed(body))
        assert response.status_code == 202
        assert response.json()["status"] == expected
    (event,) = store.events.values()
    assert event.dedupe_key == "google_forms:google_forms_main:e1"
    assert event.payload["data"]["data"] == {"Consent": "Oui, j'accepte"}  # blanks are not answers
    assert event.payload["data"]["surveyId"] == "form1"


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 401),
        ("wrong_secret", 401),
        ("stale", 401),
    ],
)
def test_bad_signatures_are_refused(
    client: TestClient, store: MemoryStore, headers: object, status: int
) -> None:
    body = submission()
    sent = headers
    if headers == "wrong_secret":
        sent = signed(body, secret="other")  # noqa: S106
    elif headers == "stale":
        sent = signed(body, at=NOW - 3600)
    response = client.post("/hooks/google_forms_main", content=body, headers=sent)  # type: ignore[arg-type]
    assert response.status_code == status
    assert not store.events


@pytest.mark.parametrize("missing", ["responseId", "eventId"])
def test_a_submission_without_its_ids_is_refused(client: TestClient, missing: str) -> None:
    body = submission(**{missing: None})
    response = client.post("/hooks/google_forms_main", content=body, headers=signed(body))
    assert response.status_code == 400


def upload(client: TestClient, body: bytes, name: str, mime: str) -> "object":
    return client.post(
        f"/upload/file_main?survey_id=panel1&filename={name}",
        content=body,
        headers={"content-type": mime},
    )


def test_a_csv_is_one_batch_and_loading_it_twice_adds_nothing(
    client: TestClient, store: MemoryStore
) -> None:
    body = "RespID;When;Note;token\n1;2027-01-15 10:00;très bien;x\n2;2027-01-15T11:00:00Z;;y\n;bad;;\n".encode()
    first = upload(client, body, "a.csv", "text/csv").json()  # type: ignore[attr-defined]
    assert first == {"rows": 2, "inserted": 2, "skipped": 1}
    assert upload(client, body, "a.csv", "text/csv").json()["inserted"] == 0  # type: ignore[attr-defined]
    event = next(iter(store.events.values()))
    assert event.payload["data"]["data"] == {"Note": "très bien"}
    assert event.payload["data"]["createdAt"] == "2027-01-15T09:00:00.000Z"  # Europe/Paris
    assert event.channel == "upload"


def test_an_xlsx_is_read_by_value(client: TestClient, store: MemoryStore) -> None:
    book = Workbook()
    sheet = book.active
    sheet.append(["RespID", "When", "Score"])
    sheet.append([7, "2027-01-15T10:00:00+00:00", 8.0])
    buffer = io.BytesIO()
    book.save(buffer)
    response = upload(client, buffer.getvalue(), "a.xlsx", XLSX)
    assert response.status_code == 202, response.text  # type: ignore[attr-defined]
    (event,) = store.events.values()
    assert (event.source_response_id, event.payload["data"]["data"]) == ("7", {"Score": "8"})


@pytest.mark.parametrize(
    ("body", "name", "mime", "status"),
    [
        (b"a,b", "a.xlsm", XLSX, 415),
        (b"a,b", "a.csv", "application/json", 415),
        (b"x" * 70000, "a.csv", "text/csv", 413),
        (b"other,columns\n1,2\n", "a.csv", "text/csv", 400),
        (b"not a zip", "a.xlsx", XLSX, 400),
    ],
)
def test_bad_files_are_refused_and_recorded(
    client: TestClient, store: MemoryStore, body: bytes, name: str, mime: str, status: int
) -> None:
    assert upload(client, body, name, mime).status_code == status  # type: ignore[attr-defined]
    assert not store.events
    assert len(store.rejections) == 1


def test_uploads_only_reach_file_instances(client: TestClient) -> None:
    response = client.post("/upload/google_forms_main?survey_id=a&filename=a.csv", content=b"x")
    assert response.status_code == 404
    assert client.post("/hooks/file_main", content=b"{}").status_code == 404
