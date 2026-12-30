"""SC3 by proxy: what a webhook or Apps Script never delivered is found by the daily reconciliation, once.
Fake Formbricks and Google Forms APIs over httpx; no live service."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from tests.support.pipeline import ROOT, load_config, rows

from connectors.formbricks import FormbricksClient
from connectors.google_forms import GoogleFormsClient
from connectors.jobs import reconcile
from pipeline_common.config.models import SurveyConfig, load_survey_file, parse_survey
from pipeline_common.config.sources import SourceConfig

pytestmark = pytest.mark.db


def as_role(db: Engine, role: str) -> Engine:
    return create_engine(db.url, connect_args={"options": f"-c role={role}"})


def study(system: str, survey_id: str) -> SurveyConfig:
    raw = load_survey_file(ROOT / "config" / "examples" / "limesurvey_ihut.yml").model_dump(
        by_alias=True, mode="json", exclude_none=True
    )
    raw["source"] = {
        "system": system, "instance": f"{system}_main", "survey_ids": [survey_id],
        "ingest": "webhook", "reconcile": "daily",
    }  # fmt: skip
    for question in raw["questions"]:
        question["labels"] = [
            {"from": "2026-01-01", **label["texts"]} for label in question["labels"]
        ]
    return parse_survey(raw)


ADULT = {"CONSENT": "Yes", "AGE": "18 or older", "PID": "p1", "PROD": "A12"}
MINOR = {**ADULT, "AGE": "Under 18", "PID": "p2"}


def run(db: Engine, source: SourceConfig, client: Any) -> Any:
    @contextmanager
    def factory(_: SourceConfig) -> Iterator[Any]:
        yield client

    return reconcile(
        as_role(db, "transform_rw"), as_role(db, "ingest_rw"), {source.instance: source}, factory
    )


def test_formbricks_missed_webhooks_are_written_once(fresh_db: Engine) -> None:
    load_config(fresh_db, study("formbricks", "svy_1"))
    listed = [
        {"id": f"r{i}", "createdAt": "2026-03-01T10:00:00.000Z", "updatedAt": "2026-03-01T10:01:00.000Z",
         "finished": True, "data": data}
        for i, data in enumerate([ADULT, MINOR], start=1)
    ]  # fmt: skip
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["x-api-key"])
        skip = int(request.url.params["skip"])
        return httpx.Response(200, json={"data": listed[skip:]})

    source = SourceConfig(
        instance="formbricks_main", system="formbricks", base_url="http://fb.test"
    )
    client = FormbricksClient(
        source, "k1", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    first = run(fresh_db, source, client)
    assert first.errors == []
    assert first.missing_in_raw == {"coffee_ihut_q2:svy_1": 1}
    assert run(fresh_db, source, client).missing_in_raw == {"coffee_ihut_q2:svy_1": 0}
    assert rows(fresh_db, "select count(*) from raw.response_event") == [(1,)]
    assert seen[0] == "k1"


def test_google_answers_are_keyed_by_title_and_a_pushed_one_is_not_repeated(
    fresh_db: Engine,
) -> None:
    load_config(fresh_db, study("google_forms", "form1"))
    titles = {"q1": "CONSENT", "q2": "AGE", "q3": "PID", "q4": "PROD"}

    def response(rid: str, at: str, data: dict[str, str]) -> dict[str, Any]:
        return {
            "responseId": rid, "createTime": at, "lastSubmittedTime": at,
            "answers": {q: {"textAnswers": {"answers": [{"value": data[t]}]}} for q, t in titles.items()},
        }  # fmt: skip

    listed = [
        response("api-1", "2026-03-01T10:00:00.900Z", ADULT),
        response("api-2", "2026-03-01T11:00:00Z", {**ADULT, "PID": "p3"}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/responses"):
            return httpx.Response(200, json={"responses": listed})
        items = [
            {"title": t, "questionItem": {"question": {"questionId": q}}} for q, t in titles.items()
        ]
        return httpx.Response(200, json={"items": items})

    with (
        fresh_db.begin() as conn
    ):  # the first one arrived by push, under the script's own response id
        conn.execute(
            text(
                "insert into raw.response_event (source_system, source_instance, ingest_channel, "
                "source_survey_id, source_response_id, event_type, dedupe_key, source_event_at, payload, "
                "payload_sha256, signature_status) values ('google_forms', 'google_forms_main', 'webhook', "
                "'form1', 'script-1', 'submit', 'k', '2026-03-01T10:00:00Z', cast(:p as jsonb), '\\x00', 'valid')"
            ),
            {"p": json.dumps({"event": "submit", "data": {}})},
        )
    source = SourceConfig(
        instance="google_forms_main",
        system="google_forms",
        service_account_secret="sa",  # noqa: S106
    )
    client = GoogleFormsClient(
        source, "token", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    report = run(fresh_db, source, client)
    assert report.errors == []
    assert rows(fresh_db, "select source_response_id from raw.response_event order by 1") == [
        ("api-2",),
        ("script-1",),
    ]
    stored = rows(
        fresh_db,
        "select payload #>> '{data,data,AGE}' from raw.response_event where source_response_id = 'api-2'",
    )
    assert stored == [("18 or older",)]
