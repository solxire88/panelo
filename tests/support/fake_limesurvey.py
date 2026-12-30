"""A stand-in for LimeSurvey RemoteControl 2 over httpx: the calls and reply shapes the connector uses.
It follows the published API; it has not been compared with a live server."""

import base64
import json
from typing import Any

import httpx


class FakeLimeSurvey:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.calls: list[str] = []
        self.password = "s3cret"  # noqa: S105 (a fake)

    def add(
        self,
        response_id: int,
        *,
        consent: str = "Yes",
        age: str = "18 or older",
        liking: str = "Like moderately",
        panelist: str | None = None,
        product: str = "A12",
        comment: str = "",
        submitted: str = "2026-03-02 10:00:00",
        language: str = "en",
    ) -> None:
        self.rows[response_id] = {
            "id": str(response_id),
            "submitdate": submitted,
            "startdate": submitted,
            "datestamp": submitted,
            "lastpage": "2",
            "startlanguage": language,
            "seed": "1234",
            "token": "tok-secret",
            "ipaddr": "192.0.2.7",
            "CONSENT": consent,
            "AGE": age,
            "LIKING": liking,
            "PID": panelist or f"LS-{response_id:05d}",
            "PROD": product,
            "COMMENT": comment,
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        self.calls.append(method)
        return httpx.Response(
            200, json={"id": 1, "result": self._result(method, params), "error": None}
        )

    def _result(self, method: str, params: list[Any]) -> Any:
        if method == "get_session_key":
            return (
                "key1"
                if params[1] == self.password
                else {"status": "Invalid user name or password"}
            )
        if method == "release_session_key":
            return "OK"
        assert method == "export_responses"
        first = params[7]
        rows = [{str(i): row} for i, row in sorted(self.rows.items()) if i >= first]
        if not rows:
            return {"status": "No Data, could not get max id."}
        return base64.b64encode(json.dumps({"responses": rows}).encode()).decode()

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))
