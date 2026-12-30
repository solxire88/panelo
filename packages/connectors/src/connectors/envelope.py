"""The common envelope every source writes into `raw.response_event.payload` (ADR 0016)."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


class SourceError(Exception):
    """A source could not be read; the message never holds respondent data or a credential."""


@dataclass(frozen=True)
class Response:
    """One response as a source returned it, already without metadata columns."""

    response_id: str
    survey_id: str
    created_at: datetime
    updated_at: datetime
    finished: bool
    language: str | None
    answers: dict[str, Any] = field(default_factory=dict)

    def payload(self, event: str) -> dict[str, Any]:
        return {
            "event": event,
            "data": {
                "id": self.response_id,
                "surveyId": self.survey_id,
                "finished": self.finished,
                "createdAt": iso(self.created_at),
                "updatedAt": iso(self.updated_at),
                "language": self.language,
                "meta": {},
                "data": self.answers,
            },
        }

    def content_hash(self) -> str:
        """Changes when the response changes: the synthetic event id of a pulled row."""
        body = json.dumps(
            {"a": self.answers, "f": self.finished, "u": iso(self.updated_at)},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(body.encode()).hexdigest()[:24]


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_iso(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
