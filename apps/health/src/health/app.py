"""The health pages (brief P5): Overview, Sources, Data quality, Quarantine, Privacy, Runs.

Read only: GET routes, a `health_ro` connection that may only select, and a read-only transaction. Every
table shows the SQL behind it, so each number can be traced. No respondent data is selected anywhere.
"""

import html
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response

Row = Sequence[Any]
Query = Callable[[str], tuple[list[str], list[Row]]]


@dataclass(frozen=True)
class Panel:
    title: str
    sql: str
    empty: str = "nothing to show"


LATEST_HEALTH = (
    "select distinct on (source_instance, survey_key) survey_key, source_instance, status, "
    "array_to_string(reasons, '; ') as reason, last_event_at, events_last_hour, expected_last_hour, checked_at "
    "from meta.source_health order by source_instance, survey_key, checked_at desc"
)

PAGES: dict[str, tuple[str, list[Panel]]] = {
    "/": (
        "Overview",
        [
            Panel(
                "Can today's numbers be trusted? One status per survey",
                LATEST_HEALTH,
                "no health check has run yet",
            ),
            Panel(
                "Open alerts",
                "select severity, rule_key, scope, message, opened_at from meta.alert_event "
                "where resolved_at is null order by severity, opened_at",
                "no open alert",
            ),
        ],
    ),
    "/sources": (
        "Sources",
        [
            Panel(
                "Health checks of the last 24 hours",
                "select checked_at, survey_key, source_instance, status, events_last_hour, "
                "expected_last_hour, freshness_minutes from meta.source_health "
                "where checked_at > now() - interval '24 hours' order by checked_at desc limit 300",
            )
        ],
    ),
    "/quality": (
        "Data quality",
        [
            Panel(
                "Latest result of every dbt test and Soda check",
                "select tool, check_name, object_name, severity, status, failures, executed_at from ("
                "select distinct on (tool, check_name) * from meta.quality_check_result "
                "order by tool, check_name, executed_at desc) as latest "
                "order by status = 'pass', tool, check_name",
            )
        ],
    ),
    "/quarantine": (
        "Quarantine",
        [
            Panel(
                "Held and flagged records by rule (counts only)",
                "select rule_code, severity, grain, survey_key, count(*) as records, "
                "min(first_detected_at) as first_seen from quarantine.rejected_records "
                "group by 1, 2, 3, 4 order by 2, 1",
                "nothing is held or flagged",
            )
        ],
    ),
    "/privacy": (
        "Privacy",
        [
            Panel(
                "Responses deleted by the age and consent gate",
                "select purge_date, survey_key, reason, responses from meta.purged_response_count "
                "order by purge_date desc, survey_key, reason limit 100",
            ),
            Panel(
                "Erasure requests",
                "select request_id, status, mode, requested_at, due_at, completed_at, verified_at "
                "from meta.erasure_status order by requested_at desc limit 100",
                "no erasure request",
            ),
            Panel(
                "Privacy jobs per day",
                "select action_date, action_type, actions from meta.privacy_activity "
                "order by action_date desc, action_type limit 100",
            ),
        ],
    ),
    "/runs": (
        "Runs",
        [
            Panel(
                "Last 100 runs",
                "select started_at, finished_at, job_name, trigger, status, events_in, responses_upserted, "
                "rows_quarantined, error_class from meta.pipeline_run order by started_at desc limit 100",
            )
        ],
    ),
}

# Panelo identity. Everything is served by this app: the pages load nothing from another host.
STATIC = Path(__file__).parent / "static"
STATIC_FILES = {
    path.relative_to(STATIC).as_posix(): path
    for path in sorted(STATIC.rglob("*"))
    if path.is_file()
}
MEDIA_TYPES = {
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}

# cell value -> (pill class, icon path); the value itself stays as the word next to the icon
_PASS = ("ok", "M4 9l3.5 3.5L14 5.5")
_WARN = ("warn", "M9 4v6M9 13v1")
_FAIL = ("critical", "M5 5l8 8M13 5l-8 8")
STATES = {
    "ok": _PASS,
    "pass": _PASS,
    "success": _PASS,
    "succeeded": _PASS,
    "warn": _WARN,
    "warning": _WARN,
    "critical": _FAIL,
    "error": _FAIL,
    "fail": _FAIL,
    "failed": _FAIL,
    "failure": _FAIL,
}
STATE_COLUMNS = ("status", "severity")


def cell(column: str, value: Any) -> str:
    if value is None:
        return "<td></td>"
    # "error" as a severity is how much a check matters, not a result: only warn and critical are alerts there
    if column in STATE_COLUMNS and value in STATES and (column, value) != ("severity", "error"):
        kind, path = STATES[value]
        return (
            f'<td><span class="pill {kind}"><svg width="12" height="12" viewBox="0 0 18 18" '
            f'aria-hidden="true"><path d="{path}"/></svg>{html.escape(value)}</span></td>'
        )
    text = str(value)
    wrap = ' class="long"' if len(text) > 48 else ""  # long check names must not push columns away
    return f"<td{wrap}>{html.escape(text)}</td>"


def render(path: str, query: Query) -> str:
    title, panels = PAGES[path]
    current = ' aria-current="page"'
    nav = "".join(
        f'<a href="{p}"{current if p == path else ""}>{html.escape(t)}</a>'
        for p, (t, _) in PAGES.items()
    )
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)} - Panelo pipeline health</title>"
        '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">'
        '<link rel="stylesheet" href="/static/fonts.css">'
        '<link rel="stylesheet" href="/static/health.css">'
        '<header><div class="bar"><img src="/static/logo-dark.svg" width="121" height="32" alt="Panelo">'
        '<span class="app">Pipeline health</span><span class="mode">read only</span></div>'
        f"<nav>{nav}</nav></header><main><h1>{html.escape(title)}</h1>"
    ]
    for panel in panels:
        columns, rows = query(panel.sql)
        parts.append(f"<section><h2>{html.escape(panel.title)}</h2>")
        if rows:
            head = "".join(f"<th>{html.escape(c)}</th>" for c in columns)
            body = "".join(
                f"<tr>{''.join(cell(c, v) for c, v in zip(columns, row, strict=False))}</tr>"
                for row in rows
            )
            parts.append(f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>')
        else:
            parts.append(f'<p class="empty">{html.escape(panel.empty)}</p>')
        parts.append(f"<p><code>{html.escape(panel.sql)}</code></p></section>")
    parts.append("</main></html>")
    return "".join(parts)


def postgres_query(env: os._Environ[str] | dict[str, str]) -> Query:
    password_file = env.get("DB_PASSWORD_FILE", "/run/secrets/health_ro_password")

    def query(sql: str) -> tuple[list[str], list[Row]]:
        conn = psycopg2.connect(
            host=env.get("DB_HOST", "postgres"),
            port=int(env.get("DB_PORT", "5432")),
            dbname=env.get("DB_NAME", "warehouse"),
            user=env.get("DB_USER", "health_ro"),
            password=Path(password_file).read_text(encoding="utf-8").strip(),
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
            connect_timeout=5,
        )
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql)
                return [c.name for c in cursor.description or []], cursor.fetchall()
        finally:
            conn.close()

    return query


def create_app(query: Query | None = None) -> FastAPI:
    run = query or postgres_query(os.environ)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @app.get("/static/{name:path}")
    def static(name: str) -> Response:
        # only the files listed at start-up: a request cannot name any other path
        file = STATIC_FILES.get(name)
        if file is None:
            return Response(status_code=404)
        return Response(file.read_bytes(), media_type=MEDIA_TYPES.get(file.suffix))

    for path in PAGES:

        def page(path: str = path) -> HTMLResponse:
            try:
                return HTMLResponse(render(path, run))
            except psycopg2.Error:
                return HTMLResponse(
                    "<p>The database cannot be read right now.</p>", status_code=503
                )

        app.add_api_route(path, page, methods=["GET"], response_class=HTMLResponse)
    return app
