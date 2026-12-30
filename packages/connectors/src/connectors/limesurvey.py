"""LimeSurvey RemoteControl 2 (JSON-RPC): read responses, nothing else.

The API user needs only read permission on the surveys. Answers are exported with their label text
(`long`) under question codes (`code`), so the survey YAML maps codes to question keys and labels to values
exactly as for Formbricks. The survey must record dates (LimeSurvey setting "Date stamp"): without it every
response carries the same placeholder date and cannot be placed in time.
"""

import base64
import binascii
import json
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from connectors.envelope import Response, SourceError
from pipeline_common.config.sources import SourceConfig

PLACEHOLDER_YEAR = 1980  # what LimeSurvey writes when date stamps are off
# statuses that mean "there is nothing to export", not an error
EMPTY_STATUSES = ("no data", "no response", "no responses")


class LimeSurveyClient:
    def __init__(
        self, source: SourceConfig, password: str, *, http: httpx.Client | None = None
    ) -> None:
        if not source.base_url or not source.username:  # SourceConfig already requires both
            raise SourceError(f"source {source.instance}: base_url and username are needed")
        self._url = source.base_url
        self._username = source.username
        self._password = password
        self._source = source
        self._http = http or httpx.Client(timeout=60)
        self._key: str | None = None
        self.skipped_without_date = 0

    def _call(self, method: str, *params: Any) -> Any:
        try:
            reply = self._http.post(
                self._url, json={"method": method, "params": list(params), "id": 1}
            )
            reply.raise_for_status()
            body = reply.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SourceError(f"LimeSurvey {method} failed: {error.__class__.__name__}") from error
        if body.get("error"):
            raise SourceError(f"LimeSurvey {method} returned an error")
        return body.get("result")

    def __enter__(self) -> "LimeSurveyClient":
        result = self._call("get_session_key", self._username, self._password)
        if not isinstance(result, str):
            raise SourceError("LimeSurvey refused the login")
        self._key = result
        return self

    def __exit__(self, *_: object) -> None:
        if self._key:
            self._call("release_session_key", self._key)
            self._key = None

    def responses(self, survey_id: str, first_id: int = 1) -> Iterator[Response]:
        """Completed responses with id >= first_id, in id order."""
        result = self._call(
            "export_responses",
            self._key,
            int(survey_id),
            "json",
            None,  # every language
            "complete",
            "code",
            "long",
            first_id,
        )
        rows = _decode(result)
        for row in sorted(rows, key=lambda r: int(r["id"])):
            response = self._to_response(survey_id, row)
            if response is not None:
                yield response

    def _date(self, value: Any) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            moment = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        if moment.year <= PLACEHOLDER_YEAR:
            return None
        return moment.replace(tzinfo=ZoneInfo(self._source.timezone))

    def _to_response(self, survey_id: str, row: dict[str, Any]) -> Response | None:
        submitted = self._date(row.get("submitdate"))
        if submitted is None:
            self.skipped_without_date += 1
            return None
        started = self._date(row.get("startdate")) or submitted
        metadata = set(self._source.drop_columns) | {
            "submitdate",
            "startdate",
            "datestamp",
            "startlanguage",
        }
        nulls = set(self._source.null_values)
        answers = {
            key: value
            for key, value in row.items()
            if key not in metadata and value is not None and str(value) not in nulls
        }
        return Response(
            response_id=str(row["id"]),
            survey_id=survey_id,
            created_at=started,
            updated_at=submitted,
            finished=True,
            language=row.get("startlanguage") or None,
            answers=answers,
        )


def _decode(result: Any) -> list[dict[str, Any]]:
    """The export is base64 JSON; rows are a list, sometimes each wrapped as {"<id>": row}."""
    if isinstance(result, dict):
        status = str(result.get("status", "")).lower()
        if any(word in status for word in EMPTY_STATUSES):
            return []
        raise SourceError(f"LimeSurvey export refused: {result.get('status')}")
    try:
        document = json.loads(base64.b64decode(result))
        rows = document["responses"]
    except (TypeError, KeyError, ValueError, binascii.Error) as error:
        raise SourceError("LimeSurvey export is not the expected base64 JSON") from error
    unwrapped = []
    for row in rows:
        if "id" not in row and len(row) == 1:
            row = next(iter(row.values()))
        unwrapped.append(row)
    return unwrapped
