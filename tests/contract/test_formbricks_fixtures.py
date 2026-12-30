"""Contract tests over the recorded Formbricks 6.2.3 webhooks (task 6).

These pin down what the receiver (task 8) and the staging adapter (task 10) may rely on:
Standard Webhooks signatures over the raw body, the event sequence, cumulative answers, and where
hidden fields live. Standard library only; fixtures are synthetic.
"""

import base64
import hashlib
import hmac
import itertools
import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "formbricks"
SECRET = (FIXTURES / "webhook_secret.txt").read_text(encoding="utf-8").strip()
SEQUENCE = [
    ("01_response_created", "responseCreated", False),
    ("02_response_updated_partial", "responseUpdated", False),
    ("03_response_updated_finished", "responseUpdated", True),
    ("04_response_finished", "responseFinished", True),
]
RESPONDENTS = ["adult_smoker", "underage"]
FILES = sorted(FIXTURES.glob("*/*.json"))


def load(respondent: str, name: str) -> dict:
    return json.loads((FIXTURES / respondent / f"{name}.json").read_text(encoding="utf-8"))


def sign(secret: str, webhook_id: str, timestamp: str, body: str) -> str:
    """Standard Webhooks: base64 HMAC-SHA256 over 'id.timestamp.body' with the base64-decoded key."""
    key = base64.b64decode(secret.removeprefix("whsec_"))
    digest = hmac.new(key, f"{webhook_id}.{timestamp}.{body}".encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def signatures(record: dict) -> list[str]:
    """The header holds space-separated 'v1,<base64>' entries."""
    return [part.removeprefix("v1,") for part in record["headers"]["webhook-signature"].split(" ")]


def test_all_fixtures_present() -> None:
    assert len(FILES) == len(RESPONDENTS) * len(SEQUENCE)


@pytest.mark.parametrize("path", FILES, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_signature_headers_present_and_valid(path: Path) -> None:
    record = json.loads(path.read_text(encoding="utf-8"))
    headers = record["headers"]
    assert {"webhook-id", "webhook-timestamp", "webhook-signature"} <= headers.keys()
    assert headers["webhook-signature"].startswith("v1,")
    expected = sign(SECRET, headers["webhook-id"], headers["webhook-timestamp"], record["body"])
    assert hmac.compare_digest(expected, signatures(record)[0])


@pytest.mark.parametrize("path", FILES, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_one_changed_byte_breaks_the_signature(path: Path) -> None:
    record = json.loads(path.read_text(encoding="utf-8"))
    headers = record["headers"]
    tampered = (
        record["body"]
        .replace("responseCreated", "responseCreateD")
        .replace("finished", "finishes", 1)
    )
    if tampered == record["body"]:
        tampered = record["body"] + " "
    expected = sign(SECRET, headers["webhook-id"], headers["webhook-timestamp"], tampered)
    assert not hmac.compare_digest(expected, signatures(record)[0])


def test_wrong_secret_does_not_verify() -> None:
    record = load("adult_smoker", "01_response_created")
    headers = record["headers"]
    other = "whsec_" + base64.b64encode(b"not-the-secret-not-the-secret-123").decode()
    assert not hmac.compare_digest(
        sign(other, headers["webhook-id"], headers["webhook-timestamp"], record["body"]),
        signatures(record)[0],
    )


def test_body_hash_matches_recorded_raw_body() -> None:
    for path in FILES:
        record = json.loads(path.read_text(encoding="utf-8"))
        assert hashlib.sha256(record["body"].encode()).hexdigest() == record["body_sha256"]


@pytest.mark.parametrize("respondent", RESPONDENTS)
def test_event_sequence(respondent: str) -> None:
    for name, event, finished in SEQUENCE:
        body = json.loads(load(respondent, name)["body"])
        assert body["event"] == event
        assert body["data"]["finished"] is finished


@pytest.mark.parametrize("respondent", RESPONDENTS)
def test_webhook_ids_are_unique_per_event(respondent: str) -> None:
    ids = [load(respondent, name)["headers"]["webhook-id"] for name, _, _ in SEQUENCE]
    assert len(set(ids)) == len(ids)


@pytest.mark.parametrize("respondent", RESPONDENTS)
def test_answers_are_cumulative(respondent: str) -> None:
    """The recorded client sent only NEW answers at each step (see scripts/formbricks-recorder/record.py),
    yet every later webhook carries all earlier answers: Formbricks merges them server side."""
    answers = [
        json.loads(load(respondent, name)["body"])["data"]["data"] for name, _, _ in SEQUENCE
    ]
    for earlier, later in itertools.pairwise(answers):
        assert earlier.items() <= later.items()
    assert answers[-1].keys() > answers[0].keys()


@pytest.mark.parametrize("respondent", RESPONDENTS)
def test_one_response_id_across_all_events(respondent: str) -> None:
    ids = {json.loads(load(respondent, name)["body"])["data"]["id"] for name, _, _ in SEQUENCE}
    assert len(ids) == 1


def test_hidden_fields_travel_inside_data() -> None:
    data = json.loads(load("adult_smoker", "01_response_created")["body"])["data"]["data"]
    assert data["panelist_id"] == "P-FR-000101"
    assert {"panel_source", "sample_cell"} <= data.keys()


def test_underage_fixture_carries_the_failing_age_band() -> None:
    data = json.loads(load("underage", "04_response_finished")["body"])["data"]["data"]
    assert data["age_band"] == "Under 18"
    assert data["consent"] == "accepted"


def test_survey_definition_matches_answer_keys() -> None:
    survey = json.loads((FIXTURES / "survey_definition.json").read_text(encoding="utf-8"))
    element_ids = {e["id"] for block in survey["blocks"] for e in block["elements"]}
    hidden = set(survey["hiddenFields"]["fieldIds"])
    answered = json.loads(load("adult_smoker", "04_response_finished")["body"])["data"][
        "data"
    ].keys()
    assert set(answered) == element_ids | hidden
