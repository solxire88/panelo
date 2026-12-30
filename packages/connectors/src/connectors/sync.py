"""Write pulled responses into raw, as `ingest_rw`, one batch and one transaction per page.

Two modes (brief sections 3.8 and 5.4):

- new rows (`screen_first=False`): written as received; the gate screens, counts and deletes them.
- already-seen or reconciliation rows (`screen_first=True`): the screener is applied in memory and a
  response that would not pass is neither written nor counted, so a daily re-read cannot count it twice.

A row's dedupe key is made of its content, so reading it again stores nothing.
"""

import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Engine

from connectors.envelope import Response, iso
from pipeline_common.config.models import SurveyConfig
from privacy.decision import Verdict
from privacy.gate import verdict_of

PAGE = 500


@dataclass
class SyncReport:
    received: int = 0
    inserted: int = 0
    screened_out: int = 0
    last_id: str | None = None


_BATCH = text(
    """
    insert into raw.ingest_batch
      (batch_id, source_system, source_instance, source_survey_id, channel, cursor_from, cursor_to,
       rows_received, status, finished_at)
    values (:batch, :system, :instance, :survey, :channel, :first, :last, :received, 'succeeded', now())
    """
)
_EVENT = text(
    """
    insert into raw.response_event
      (source_system, source_instance, ingest_channel, source_survey_id, source_response_id,
       source_event_id, event_type, dedupe_key, source_event_at, payload, payload_sha256,
       signature_status, batch_id)
    values (:system, :instance, :channel, :survey, :response, :event_id, :event_type, :dedupe, :at,
            cast(:payload as jsonb), :sha, 'not_applicable', :batch)
    on conflict do nothing
    """
)


def write_page(
    engine: Engine,
    config: SurveyConfig,
    survey_id: str,
    page: Sequence[Response],
    *,
    report: SyncReport,
    received_at: datetime,
    screen_first: bool,
    channel: str = "pull",
    event_type: str = "pulled_row",
    cursor: bool = True,
) -> None:
    """One transaction: the batch row and its events. `cursor=False` leaves the pull cursor alone."""
    system, instance = config.source.system, config.source.instance
    batch = str(uuid.uuid4())
    keep = []
    for response in page:
        report.received += 1
        if screen_first:
            verdict = verdict_of(config, response.answers, iso(response.created_at), received_at)
            if verdict is not Verdict.PASS:
                report.screened_out += 1
                continue
        keep.append(response)
    ids = [r.response_id for r in page]
    with engine.begin() as conn:
        conn.execute(
            _BATCH,
            {
                "batch": batch,
                "system": system,
                "instance": instance,
                "survey": survey_id,
                "channel": channel,
                "first": ids[0] if cursor and ids else None,
                "last": ids[-1] if cursor and ids else None,
                "received": len(page),
            },
        )
        inserted = 0
        for response in keep:
            event_id = f"{survey_id}:{response.response_id}:{response.content_hash()}"
            payload = json.dumps(response.payload(event_type), ensure_ascii=False)
            result = conn.execute(
                _EVENT,
                {
                    "system": system,
                    "instance": instance,
                    "channel": channel,
                    "survey": survey_id,
                    "response": response.response_id,
                    "event_id": event_id,
                    "event_type": event_type,
                    "dedupe": f"{system}:{instance}:{event_id}",
                    "at": response.updated_at,
                    "payload": payload,
                    "sha": hashlib.sha256(payload.encode()).digest(),
                    "batch": batch,
                },
            )
            inserted += result.rowcount
        conn.execute(
            text("update raw.ingest_batch set rows_inserted = :n where batch_id = :batch"),
            {"n": inserted, "batch": batch},
        )
    report.inserted += inserted
    if ids:
        report.last_id = ids[-1]


def pages(responses: Iterable[Response]) -> Iterable[list[Response]]:
    page: list[Response] = []
    for response in responses:
        page.append(response)
        if len(page) == PAGE:
            yield page
            page = []
    if page:
        yield page
