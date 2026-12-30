"""Right to erasure (GDPR art. 17), delete mode (brief section 8.5).

    request_erasure   intake: stores the HMAC of the identifier, never the identifier
    run_erasure       one transaction: delete the person from every layer, add them to the suppression
                      list, verify there is nothing left, then record it (counts only)
    verify_request    the second verification, after the next completed transform run

Matching is by respondent key: the HMAC of the identifier, made with the same key and prefix the gate uses.
Events the gate has not screened yet carry no key, so their identity is read from the payload and hashed the
same way; nobody escapes because their events are still waiting.

Marts hold only aggregates (no key, no response id), so they are rebuilt from the cleaned facts by the next
transform run; the second verification checks that they agree with the facts again.
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from privacy.gate import (
    GATE_LOCK,
    _Event,
    _identity,
    _pending_responses,
    _Response,
    ensure_key_registered,
    latest_configs,
)
from privacy.pseudonym import HmacKey, KeyProblem, respondent_key

DUE_AFTER = timedelta(days=30)  # the legal deadline; the alert fires at 7 days
OPEN_STATUSES = ("received", "in_progress")

# Tables that hold rows per event (child tables first) and per response, in the dbt layers.
BY_EVENT = (
    ("staging", "stg_answers_long", "event_id"),
    ("staging", "stg_events", "event_id"),
    ("intermediate", "int_answers_mapped", "event_id"),
    ("intermediate", "int_response_latest", "latest_event_id"),
)


class ErasureError(Exception):
    """An erasure could not be completed or verified. Nothing was deleted by the failing attempt."""


@dataclass
class ErasureReport:
    request_id: str
    status: str
    responses: int = 0
    deleted: dict[str, int] = field(default_factory=dict)


def request_erasure(
    engine: Engine, key: HmacKey, identifier: str, *, now: datetime | None = None
) -> str:
    """Record a request for one panelist id. Only its HMAC is stored; returns the request id."""
    now = now or datetime.now(UTC)
    request_id = str(uuid.uuid4())
    with engine.begin() as conn:
        ensure_key_registered(conn, key)
        conn.execute(
            text(
                """
                insert into privacy.erasure_request
                  (request_id, identifier_type, identifier_hmac, key_version, requested_at, due_at, status)
                values (:id, 'panelist_id', :h, :v, :at, :due, 'received')
                """
            ),
            {
                "id": request_id,
                "h": respondent_key(key, identifier),
                "v": key.version,
                "at": now,
                "due": now + DUE_AFTER,
            },
        )
    return request_id


def _wide_marts(conn: Connection) -> list[str]:
    """The per-survey tables (marts.mart_survey__<key>): they hold one row per response."""
    return list(
        conn.execute(
            text(
                "select table_name from information_schema.tables where table_schema = 'marts' "
                "and table_name like 'mart\\_survey\\_\\_%' order by 1"
            )
        ).scalars()
    )


def _exists(conn: Connection, table: str) -> bool:
    return bool(conn.execute(text("select to_regclass(:t) is not null"), {"t": table}).scalar())


def _responses_of_person(conn: Connection, key: HmacKey, hmac_value: str) -> list[_Response]:
    """Every response of this person: the keyed ones, and the unscreened ones found by hashing."""
    keyed = conn.execute(
        text(
            """
            select distinct e.source_system, e.source_instance, e.source_survey_id,
                   coalesce(e.source_response_id, 'event:' || e.event_id)
            from raw.response_event e
            join privacy.event_respondent p using (event_id)
            where p.respondent_key = :h
            """
        ),
        {"h": hmac_value},
    ).all()
    wanted = {tuple(row) for row in keyed}

    configs = latest_configs(conn)
    for response in _pending_responses(conn):
        config = configs.get((response.system, response.survey_id))
        identity = _identity(config, response) if config else None
        if (
            identity is not None
            and respondent_key(key, identity[0], normalization=identity[1]) == hmac_value
        ):
            wanted.add((response.system, response.instance, response.survey_id, response.key))

    responses: list[_Response] = []
    for system, instance, survey_id, rkey in sorted(wanted):
        events = conn.execute(
            text(
                """
                select event_id, event_type, screen_state, received_at, source_event_at,
                       payload #> '{data,data}', payload #>> '{data,createdAt}'
                from raw.response_event
                where source_system = :s and source_instance = :i and source_survey_id = :v
                  and coalesce(source_response_id, 'event:' || event_id) = :r
                """
            ),
            {"s": system, "i": instance, "v": survey_id, "r": rkey},
        ).all()
        responses.append(
            _Response(
                system,
                survey_id,
                [
                    _Event(
                        r[0], r[1], r[2], r[3], r[4], r[5] if isinstance(r[5], dict) else {}, r[6]
                    )
                    for r in events
                ],
                instance=instance,
                key=rkey,
            )
        )
    return [r for r in responses if r.events]


def _count(conn: Connection, sql: str, params: dict[str, Any]) -> int:
    return int(conn.execute(text(sql), params).scalar() or 0)


def _remaining(
    conn: Connection, event_ids: list[int], response_ids: list[str], hmac_value: str
) -> dict[str, int]:
    """Rows left that belong to this person, in every table that can hold them. All must be 0."""
    left = {
        "raw.response_event": _count(
            conn,
            "select count(*) from raw.response_event where event_id = any(:ids)",
            {"ids": event_ids},
        ),
        "privacy.event_respondent": _count(
            conn,
            "select count(*) from privacy.event_respondent where respondent_key = :h",
            {"h": hmac_value},
        ),
    }
    for schema, table, column in BY_EVENT:
        if _exists(conn, f"{schema}.{table}"):
            left[f"{schema}.{table}"] = _count(
                conn,
                f"select count(*) from {schema}.{table} where {column} = any(:ids)",  # noqa: S608
                {"ids": event_ids},
            )
    if _exists(conn, "core.fact_response"):
        left["core.fact_response"] = _count(
            conn,
            "select count(*) from core.fact_response where source_response_id = any(:r) "
            "or respondent_key = :h",
            {"r": response_ids, "h": hmac_value},
        )
    if _exists(conn, "core.fact_answer") and _exists(conn, "core.fact_response"):
        left["core.fact_answer"] = _count(
            conn,
            "select count(*) from core.fact_answer where response_key not in "
            "(select response_key from core.fact_response)",
            {},
        )
    left["privacy.text_redaction"] = _count(
        conn,
        "select count(*) from privacy.text_redaction where source_response_id = any(:r)",
        {"r": response_ids},
    )
    if _exists(conn, "core.fact_response"):
        for table in _wide_marts(conn):
            left[f"marts.{table}"] = _count(
                conn,
                f'select count(*) from marts."{table}" where response_key not in '  # noqa: S608
                "(select response_key from core.fact_response)",
                {},
            )
    if _exists(conn, "core.fact_answer_text") and _exists(conn, "core.fact_response"):
        left["core.fact_answer_text"] = _count(
            conn,
            "select count(*) from core.fact_answer_text where response_key not in "
            "(select response_key from core.fact_response)",
            {},
        )
    if _exists(conn, "core.dim_respondent"):
        left["core.dim_respondent"] = _count(
            conn,
            "select count(*) from core.dim_respondent where respondent_key = :h",
            {"h": hmac_value},
        )
    return left


def run_erasure(
    engine: Engine,
    key: HmacKey,
    request_id: str,
    *,
    now: datetime | None = None,
    run_id: str | None = None,
) -> ErasureReport:
    now = now or datetime.now(UTC)
    try:
        return _erase(engine, key, request_id, now, run_id)
    except ErasureError:
        with (
            engine.begin() as conn
        ):  # the failed attempt rolled back; mark the request so it is seen
            conn.execute(
                text(
                    "update privacy.erasure_request set status = 'failed' "
                    "where request_id = :id and status in ('received', 'in_progress')"
                ),
                {"id": request_id},
            )
        raise


def _erase(
    engine: Engine, key: HmacKey, request_id: str, now: datetime, run_id: str | None
) -> ErasureReport:
    with engine.begin() as conn:
        # the same lock as the gate: an erasure and a screening never interleave
        conn.execute(text("select pg_advisory_xact_lock(:k)"), {"k": GATE_LOCK})
        request = conn.execute(
            text(
                "select identifier_hmac, key_version, status from privacy.erasure_request "
                "where request_id = :id for update"
            ),
            {"id": request_id},
        ).one_or_none()
        if request is None:
            raise ErasureError(f"no such erasure request: {request_id}")
        hmac_value, key_version, status = request
        if status not in OPEN_STATUSES:
            return ErasureReport(
                request_id, status
            )  # already done: running it again changes nothing
        if key_version != key.version:
            raise KeyProblem(
                f"the request was made with key version {key_version}, not {key.version}"
            )
        ensure_key_registered(conn, key)

        responses = _responses_of_person(conn, key, hmac_value)
        event_ids = sorted(e.event_id for r in responses for e in r.events)
        response_ids = sorted({r.key for r in responses})
        deleted: dict[str, int] = {}

        if event_ids:
            # the derived layers first: child tables, then facts of these responses
            for schema, table, column in BY_EVENT:
                if _exists(conn, f"{schema}.{table}"):
                    result = conn.execute(
                        text(f"delete from {schema}.{table} where {column} = any(:ids)"),  # noqa: S608
                        {"ids": event_ids},
                    )
                    deleted[f"{schema}.{table}"] = result.rowcount
            if _exists(conn, "core.fact_response"):
                for table in _wide_marts(conn):
                    result = conn.execute(
                        text(
                            f'delete from marts."{table}" where response_key in (select response_key '  # noqa: S608
                            "from core.fact_response where source_response_id = any(:r) "
                            "or respondent_key = :h)"
                        ),
                        {"r": response_ids, "h": hmac_value},
                    )
                    deleted[f"marts.{table}"] = result.rowcount
                if _exists(conn, "core.fact_answer"):
                    result = conn.execute(
                        text(
                            "delete from core.fact_answer where response_key in (select response_key "
                            "from core.fact_response where source_response_id = any(:r) "
                            "or respondent_key = :h)"
                        ),
                        {"r": response_ids, "h": hmac_value},
                    )
                    deleted["core.fact_answer"] = result.rowcount
                if _exists(conn, "core.fact_answer_text"):
                    result = conn.execute(
                        text(
                            "delete from core.fact_answer_text where response_key in (select "
                            "response_key from core.fact_response where source_response_id = any(:r) "
                            "or respondent_key = :h)"
                        ),
                        {"r": response_ids, "h": hmac_value},
                    )
                    deleted["core.fact_answer_text"] = result.rowcount
                result = conn.execute(
                    text(
                        "delete from core.fact_response where source_response_id = any(:r) "
                        "or respondent_key = :h"
                    ),
                    {"r": response_ids, "h": hmac_value},
                )
                deleted["core.fact_response"] = result.rowcount
            if _exists(conn, "core.dim_respondent"):
                result = conn.execute(
                    text("delete from core.dim_respondent where respondent_key = :h"),
                    {"h": hmac_value},
                )
                deleted["core.dim_respondent"] = result.rowcount
            result = conn.execute(
                text("delete from privacy.text_redaction where source_response_id = any(:r)"),
                {"r": response_ids},
            )
            deleted["privacy.text_redaction"] = result.rowcount
            result = conn.execute(
                text("delete from privacy.event_respondent where respondent_key = :h"),
                {"h": hmac_value},
            )
            deleted["privacy.event_respondent"] = result.rowcount
            result = conn.execute(
                text("delete from raw.response_event where event_id = any(:ids)"),
                {"ids": event_ids},
            )
            deleted["raw.response_event"] = result.rowcount

        # nobody comes back: a webhook re-sent for this person is deleted by the gate
        conn.execute(
            text(
                "insert into privacy.suppression (identifier_hmac, key_version, request_id) "
                "values (:h, :v, :id) on conflict (identifier_hmac) do nothing"
            ),
            {"h": hmac_value, "v": key_version, "id": request_id},
        )

        left = _remaining(conn, event_ids, response_ids, hmac_value)
        leftovers = {table: n for table, n in left.items() if n}
        if leftovers:
            raise ErasureError(
                f"verification failed, rows remain: {leftovers}"
            )  # rolls everything back

        final = "completed" if event_ids else "no_match"
        conn.execute(
            text(
                """
                update privacy.erasure_request
                set status = :s, rows_affected = cast(:rows as jsonb), completed_at = :now,
                    verified_at = case when :s = 'no_match' then :now else null end
                where request_id = :id
                """
            ),
            {
                "s": final,
                "rows": json.dumps({"responses": len(responses), **deleted}, sort_keys=True),
                "now": now,
                "id": request_id,
            },
        )
        conn.execute(
            text(
                """
                insert into audit.privacy_action
                  (action_type, actor, target, rows_affected, started_at, finished_at, run_id)
                values ('erasure', 'erasure', cast(:target as jsonb), cast(:rows as jsonb), :now, now(), :run)
                """
            ),
            {
                "target": json.dumps(
                    {
                        "request_id": request_id,
                        "identifier_type": "panelist_id",
                        "mode": "delete",
                        "outcome": final,
                    },
                    sort_keys=True,
                ),
                "rows": json.dumps({"responses": len(responses), **deleted}, sort_keys=True),
                "now": now,
                "run": run_id,
            },
        )
        return ErasureReport(request_id, final, len(responses), deleted)


def run_pending_erasures(
    engine: Engine, key: HmacKey, *, now: datetime | None = None, run_id: str | None = None
) -> list[ErasureReport]:
    with engine.connect() as conn:
        ids = list(
            conn.execute(
                text(
                    "select request_id::text from privacy.erasure_request "
                    "where status in ('received', 'in_progress') order by requested_at"
                )
            ).scalars()
        )
    return [run_erasure(engine, key, request_id, now=now, run_id=run_id) for request_id in ids]


def verify_request(engine: Engine, request_id: str, *, now: datetime | None = None) -> bool:
    """The second verification, after a transform ran since the erasure: the person is in no fact, no
    dimension and no pseudonym, and every mart agrees with the facts again. Sets verified_at when it passes."""
    now = now or datetime.now(UTC)
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "select identifier_hmac, status, verified_at from privacy.erasure_request "
                "where request_id = :id for update"
            ),
            {"id": request_id},
        ).one_or_none()
        if row is None or row[1] != "completed":
            return False
        if row[2] is not None:
            return True
        hmac_value = row[0]
        problems = _remaining(conn, [], [], hmac_value)
        if any(problems.values()):
            return False
        if _exists(conn, "marts.mart_product_scores") and _exists(conn, "core.fact_answer"):
            from_facts = _count(
                conn,
                "select count(*) from core.fact_answer a join core.fact_response r using (response_key) "
                "where a.question_key = 'overall_liking' and a.answer_value_numeric is not null "
                "and r.study_key is not null and r.product_code is not null",
                {},
            )
            in_mart = _count(
                conn, "select coalesce(sum(n_liking), 0) from marts.mart_product_scores", {}
            )
            if from_facts != in_mart:
                return False  # the marts have not been rebuilt since the erasure
        conn.execute(
            text("update privacy.erasure_request set verified_at = :now where request_id = :id"),
            {"now": now, "id": request_id},
        )
    return True


def verify_due(engine: Engine, *, now: datetime | None = None) -> list[str]:
    """Second-verify every completed request whose erasure is older than the latest successful transform
    run (the marts have been rebuilt since). Returns the ids that are now verified."""
    with engine.connect() as conn:
        ids = list(
            conn.execute(
                text(
                    """
                    select r.request_id::text from privacy.erasure_request r
                    where r.status = 'completed' and r.verified_at is null
                      and r.completed_at < (
                        select max(finished_at) from meta.pipeline_run
                        where job_name = 'transform_15min' and status = 'succeeded')
                    order by r.requested_at
                    """
                )
            ).scalars()
        )
    return [request_id for request_id in ids if verify_request(engine, request_id, now=now)]


def open_work(engine: Engine) -> bool:
    """Is there an erasure to run, or one waiting for its second verification?"""
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text(
                    "select exists (select 1 from privacy.erasure_request "
                    "where status in ('received', 'in_progress') "
                    "or (status = 'completed' and verified_at is null))"
                )
            ).scalar()
        )
