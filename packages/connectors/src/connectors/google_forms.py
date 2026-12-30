"""Google Forms API: list responses, for the daily reconciliation of what Code.gs did not deliver.

Answers are keyed by the question TITLE, in Code.gs and here alike, so the survey YAML maps titles. (The
Apps Script item id and the API question id are different encodings; titles are the common ground. A reworded
title is a renamed field: add a dated `source_fields` entry.)
"""

import json
from collections.abc import Iterator
from typing import Any

import httpx
from google.auth.transport.requests import Request
from google.oauth2 import service_account

from connectors.envelope import Response, SourceError, parse_iso
from pipeline_common.config.sources import SourceConfig

API = "https://forms.googleapis.com/v1/forms"
SCOPES = (
    "https://www.googleapis.com/auth/forms.body.readonly",
    "https://www.googleapis.com/auth/forms.responses.readonly",
)


def service_account_token(secret_json: str) -> str:
    credentials = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
        json.loads(secret_json), scopes=list(SCOPES)
    )
    credentials.refresh(Request())
    return str(credentials.token)


class GoogleFormsClient:
    def __init__(
        self, source: SourceConfig, token: str, *, http: httpx.Client | None = None
    ) -> None:
        self._api = (source.base_url or API).rstrip("/")
        self._headers = {"authorization": f"Bearer {token}"}
        self._http = http or httpx.Client(timeout=60)

    def _get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        try:
            reply = self._http.get(url, params=params, headers=self._headers)
            reply.raise_for_status()
            body: dict[str, Any] = reply.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SourceError(f"Google Forms API failed: {error.__class__.__name__}") from error
        return body

    def _titles(self, form_id: str) -> dict[str, str]:
        titles: dict[str, str] = {}
        for item in self._get(f"{self._api}/{form_id}").get("items", []):
            question = item.get("questionItem", {}).get("question", {})
            if question.get("questionId"):
                titles[question["questionId"]] = item.get("title", question["questionId"])
        return titles

    def responses(self, form_id: str) -> Iterator[Response]:
        titles = self._titles(form_id)
        page: str | None = None
        while True:
            body = self._get(
                f"{self._api}/{form_id}/responses", {"pageToken": page} if page else None
            )
            for row in body.get("responses", []):
                answers = {}
                for question_id, answer in row.get("answers", {}).items():
                    values = [
                        a.get("value", "") for a in answer.get("textAnswers", {}).get("answers", [])
                    ]
                    if values:
                        answers[titles.get(question_id, question_id)] = ", ".join(values)
                yield Response(
                    response_id=row["responseId"],
                    survey_id=form_id,
                    created_at=parse_iso(row.get("createTime") or row["lastSubmittedTime"]),
                    updated_at=parse_iso(row["lastSubmittedTime"]),
                    finished=True,
                    language=None,
                    answers=answers,
                )
            page = body.get("nextPageToken")
            if not page:
                return
