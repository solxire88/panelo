"""Formbricks management API: list responses, for the daily reconciliation of missed webhooks."""

from collections.abc import Iterator
from typing import Any

import httpx

from connectors.envelope import Response, SourceError, parse_iso
from pipeline_common.config.sources import SourceConfig

PAGE = 100


class FormbricksClient:
    def __init__(
        self, source: SourceConfig, api_key: str, *, http: httpx.Client | None = None
    ) -> None:
        if not source.base_url:
            raise SourceError(f"source {source.instance}: base_url is missing")
        self._base = source.base_url.rstrip("/")
        self._key = api_key
        self._http = http or httpx.Client(timeout=60)

    def responses(self, survey_id: str) -> Iterator[Response]:
        skip = 0
        while True:
            try:
                reply = self._http.get(
                    f"{self._base}/api/v1/management/responses",
                    params={"surveyId": survey_id, "limit": PAGE, "skip": skip},
                    headers={"x-api-key": self._key},
                )
                reply.raise_for_status()
                rows: list[dict[str, Any]] = reply.json()["data"]
                for row in rows:
                    yield Response(
                        response_id=row["id"],
                        survey_id=survey_id,
                        created_at=parse_iso(row["createdAt"]),
                        updated_at=parse_iso(row["updatedAt"]),
                        finished=bool(row.get("finished")),
                        language=row.get("language"),
                        answers=row.get("data") or {},
                    )
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
                raise SourceError(f"Formbricks API failed: {error.__class__.__name__}") from error
            if len(rows) < PAGE:
                return
            skip += PAGE
