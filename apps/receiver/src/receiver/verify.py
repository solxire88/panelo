"""Standard Webhooks verification and envelope parsing. Pure functions, no I/O.

Signature = base64(HMAC-SHA256(base64decode(secret without "whsec_"),
"{id}.{timestamp}.{raw body}")),
sent as "v1,<signature>"; the header may hold several space-separated entries (secret rotation) and
any one of them may match. The check runs on the RAW bytes, before any JSON parsing.
"""

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any


class Rejected(Exception):  # noqa: N818 (a verdict, not an error)
    """The request is refused. `reason` goes to meta.ingest_rejection, `status` to the sender."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def expected_signature(secret: str, webhook_id: str, timestamp: str, body: bytes) -> str:
    try:
        key = base64.b64decode(secret.strip().removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("webhook secret is not whsec_<base64>") from error
    message = f"{webhook_id}.{timestamp}.".encode() + body
    return base64.b64encode(hmac.new(key, message, hashlib.sha256).digest()).decode()


def verify_standard_webhooks(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: float,
    tolerance_seconds: int,
) -> str:
    """Return the webhook-id when the request is authentic and fresh, else raise Rejected (401)."""
    webhook_id = headers.get("webhook-id")
    timestamp = headers.get("webhook-timestamp")
    signature = headers.get("webhook-signature")
    if not webhook_id or not timestamp or not signature:
        raise Rejected(401, "missing_signature_headers")
    try:
        sent_at = int(timestamp)
    except ValueError:
        raise Rejected(401, "bad_timestamp") from None
    if abs(now - sent_at) > tolerance_seconds:
        raise Rejected(401, "stale_timestamp")

    expected = expected_signature(secret, webhook_id, timestamp, body)
    candidates = [
        part.removeprefix("v1,") for part in signature.split(" ") if part.startswith("v1,")
    ]
    # compare every candidate, with no early exit, so timing does not reveal which one fit
    matched = False
    for candidate in candidates:
        matched |= hmac.compare_digest(candidate.encode(), expected.encode())
    if not matched:
        raise Rejected(401, "bad_signature")
    return webhook_id


@dataclass(frozen=True)
class Envelope:
    event_type: str
    survey_id: str
    response_id: str
    event_at: datetime | None
    payload: dict[str, Any]


def parse_formbricks_envelope(body: bytes) -> Envelope:
    """Only the envelope: event, survey id, response id, source timestamp. Nothing else is read."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise Rejected(400, "malformed_envelope") from None
    if not isinstance(payload, dict):
        raise Rejected(400, "malformed_envelope")
    data = payload.get("data")
    event = payload.get("event")
    if not isinstance(event, str) or not isinstance(data, dict):
        raise Rejected(400, "malformed_envelope")
    survey_id, response_id = data.get("surveyId"), data.get("id")
    if not isinstance(survey_id, str) or not isinstance(response_id, str):
        raise Rejected(400, "malformed_envelope")
    event_at = None
    updated = data.get("updatedAt")
    if isinstance(updated, str):
        try:
            event_at = datetime.fromisoformat(updated)
        except ValueError:
            event_at = None
    return Envelope(event, survey_id, response_id, event_at, payload)


def verify_google_forms(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: float,
    tolerance_seconds: int,
) -> None:
    """Code.gs signs `sha256=<hex HMAC(secret, timestamp + "." + body)>` (brief section 8.1)."""
    timestamp = headers.get("x-timestamp")
    signature = headers.get("x-signature")
    if not timestamp or not signature:
        raise Rejected(401, "missing_signature_headers")
    try:
        sent_at = int(timestamp)
    except ValueError:
        raise Rejected(401, "bad_timestamp") from None
    if abs(now - sent_at) > tolerance_seconds:
        raise Rejected(401, "stale_timestamp")
    expected = (
        "sha256="
        + hmac.new(
            secret.strip().encode(), f"{timestamp}.".encode() + body, hashlib.sha256
        ).hexdigest()
    )
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise Rejected(401, "bad_signature")


@dataclass(frozen=True)
class GoogleSubmission:
    envelope: Envelope
    event_id: str


def parse_google_forms(body: bytes) -> GoogleSubmission:
    """The payload Code.gs sends, turned into the common envelope (ADR 0016). `responseId` and `eventId`
    are required, so dedupe never falls back to a body hash that would merge two identical answers."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise Rejected(400, "malformed_envelope") from None
    if not isinstance(payload, dict):
        raise Rejected(400, "malformed_envelope")
    text = {k: payload.get(k) for k in ("formId", "responseId", "eventId", "submittedAt")}
    answers = payload.get("answers")
    if not all(isinstance(v, str) and v for v in text.values()) or not isinstance(answers, dict):
        raise Rejected(400, "malformed_envelope")
    try:
        at = datetime.fromisoformat(str(text["submittedAt"]))
    except ValueError:
        raise Rejected(400, "malformed_envelope") from None
    if at.tzinfo is None:
        raise Rejected(400, "malformed_envelope")
    stamp = str(text["submittedAt"])
    envelope = {
        "event": "submit",
        "data": {
            "id": text["responseId"],
            "surveyId": text["formId"],
            "finished": True,
            "createdAt": stamp,
            "updatedAt": stamp,
            "language": payload.get("language"),
            "meta": {},
            "data": {k: v for k, v in answers.items() if v not in ("", None, [])},
        },
    }
    return GoogleSubmission(
        Envelope("submit", str(text["formId"]), str(text["responseId"]), at, envelope),
        str(text["eventId"]),
    )
