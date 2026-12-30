"""compute_source_health and evaluate_alerts (brief 2.2 and 9.2). Counts, names and times only.

Both take `now`, so tests can move the clock. An alert opens once per (rule, scope), is sent again every 60
minutes while it stays open, and is resolved, with a message, when its condition clears.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from pipeline_common.config.models import SurveyConfig
from privacy.gate import latest_configs

RENOTIFY = timedelta(minutes=60)
FRESHNESS_GRACE = 10  # minutes beyond the survey's freshness target
BASELINE_WEEKS = 4
MIN_EXPECTED = 5  # below this many events an hour, volume says nothing
SILENT_MINUTES = 25  # a busy source (>= 12 an hour) that sends nothing this long (SC11)
SILENT_MIN_EXPECTED = 12
KEEP_HEALTH_DAYS = 90

Send = Callable[[str], None]


@dataclass(frozen=True)
class SourceHealth:
    source_instance: str
    survey_key: str
    last_event_at: datetime | None
    events_last_hour: int
    events_silent_window: int
    expected_last_hour: float | None
    freshness_minutes: float | None
    status: str
    reasons: list[str]


@dataclass(frozen=True)
class Condition:
    rule_key: str
    scope: str
    severity: str
    message: str


def _count(conn: Connection, params: dict[str, object], start: datetime, end: datetime) -> int:
    found: int = conn.execute(
        text(
            "select count(*) from raw.response_event where source_instance = :i "
            "and source_survey_id = any(:s) and received_at > :a and received_at <= :b"
        ),
        {**params, "a": start, "b": end},
    ).scalar_one()
    return found


def _built(conn: Connection, table: str) -> bool:
    """False until the first transform run has created `table` (dbt builds everything outside raw and meta)."""
    return bool(conn.execute(text("select to_regclass(:t) is not null"), {"t": table}).scalar())


def _health_of(conn: Connection, config: SurveyConfig, now: datetime) -> SourceHealth:
    params: dict[str, object] = {"i": config.source.instance, "s": config.source.survey_ids}
    first, last = conn.execute(
        text(
            "select min(received_at), max(received_at) from raw.response_event "
            "where source_instance = :i and source_survey_id = any(:s) and received_at <= :now"
        ),
        {**params, "now": now},
    ).one()
    hour = timedelta(hours=1)
    current = _count(conn, params, now - hour, now)
    silent = _count(conn, params, now - timedelta(minutes=SILENT_MINUTES), now)
    # the same hour of the week in the weeks the survey was already receiving
    history = []
    for week in range(1, BASELINE_WEEKS + 1):
        end = now - timedelta(weeks=week)
        if first is not None and first <= end - hour:
            history.append(_count(conn, params, end - hour, end))
    expected = float(median(history)) if history else None
    # events the pipeline has not turned into an outcome yet: how long the oldest of them has waited.
    # Before the first transform run dbt has not created the outcome table, so every event is waiting.
    unprocessed = (
        "left join intermediate.int_event_outcome o on o.event_id = e.event_id "
        "where o.event_id is null and "
        if _built(conn, "intermediate.int_event_outcome")
        else "where "
    )
    waiting = conn.execute(
        text(
            f"select min(e.received_at) from raw.response_event e {unprocessed}"  # noqa: S608
            "e.source_instance = :i and e.source_survey_id = any(:s) and e.received_at <= :now"
        ),
        {**params, "now": now},
    ).scalar()
    lag = round((now - waiting).total_seconds() / 60, 1) if waiting else 0.0

    pulled = config.source.ingest == "pull"
    target = config.source.freshness_target_minutes or (20 if pulled else 15)
    reasons: list[str] = []
    status = "ok" if expected is not None else "no_baseline"
    if expected is not None and expected >= MIN_EXPECTED and current < 0.3 * expected:
        status = "warn"
        reasons.append(f"volume: {current} events in the last hour, {expected:.0f} expected")
    if expected is not None and expected >= SILENT_MIN_EXPECTED and silent == 0:
        status = "warn"
        reasons.append(
            f"silent: no event for {SILENT_MINUTES} minutes, {expected:.0f} an hour expected"
        )
    if lag > target + FRESHNESS_GRACE:
        status = "critical"
        reasons.append(f"freshness: events wait {lag:.0f} minutes, target {target}")
    return SourceHealth(
        config.source.instance,
        config.survey_key,
        last,
        current,
        silent,
        expected,
        lag,
        status,
        reasons,
    )


def compute_source_health(engine: Engine, now: datetime) -> list[SourceHealth]:
    with engine.begin() as conn:
        configs = {c.survey_key: c for c in latest_configs(conn).values() if c.status == "active"}
        found = [_health_of(conn, config, now) for _, config in sorted(configs.items())]
        for health in found:
            conn.execute(
                text(
                    "insert into meta.source_health (checked_at, source_instance, survey_key, last_event_at, "
                    "events_last_hour, expected_last_hour, freshness_minutes, status, reasons) values "
                    "(:at, :i, :k, :last, :n, :x, :lag, :status, :reasons)"
                ),
                {
                    "at": now,
                    "i": health.source_instance,
                    "k": health.survey_key,
                    "last": health.last_event_at,
                    "n": health.events_last_hour,
                    "x": health.expected_last_hour,
                    "lag": health.freshness_minutes,
                    "status": health.status,
                    "reasons": health.reasons,
                },
            )
        conn.execute(
            text("delete from meta.source_health where checked_at < :cutoff"),
            {"cutoff": now - timedelta(days=KEEP_HEALTH_DAYS)},
        )
    return found


def _source_conditions(
    health: list[SourceHealth], now: datetime, conn: Connection
) -> list[Condition]:
    conditions = []
    for h in health:
        scope = f"{h.source_instance}/{h.survey_key}"
        for reason in h.reasons:
            kind = reason.split(":", 1)[0]
            rule = {
                "volume": "volume_drop",
                "silent": "source_silent",
                "freshness": "freshness_breach",
            }[kind]
            severity = "critical" if rule == "freshness_breach" else "warn"
            if rule == "volume_drop":  # critical once it has lasted 3 hours
                opened = conn.execute(
                    text(
                        "select opened_at from meta.alert_event where rule_key = :r and scope = :s "
                        "and resolved_at is null"
                    ),
                    {"r": rule, "s": scope},
                ).scalar()
                if opened is not None and now - opened >= timedelta(hours=2):
                    severity = "critical"  # opened after 1 hour of low volume, so 3 hours in all
            conditions.append(Condition(rule, scope, severity, f"{scope}: {reason}"))
    return conditions


def _rows(conn: Connection, sql: str, **params: object) -> list[tuple[object, ...]]:
    return [tuple(r) for r in conn.execute(text(sql), params).all()]


def _pipeline_conditions(conn: Connection, now: datetime) -> list[Condition]:
    found: list[Condition] = []
    last_runs = [
        r[0]
        for r in _rows(
            conn,
            "select status from meta.pipeline_run where job_name = 'transform_15min' "
            "and started_at <= :now order by started_at desc limit 2",
            now=now,
        )
    ]
    if len(last_runs) == 2 and all(s != "succeeded" for s in last_runs):
        found.append(Condition("run_failed", "transform_15min", "critical",
                               "the last 2 transform runs failed"))  # fmt: skip
    for tool, check, failures in _rows(
        conn,
        "select tool, check_name, failures from ("
        "  select distinct on (tool, check_name) tool, check_name, failures, status, severity "
        "  from meta.quality_check_result where executed_at <= :now "
        "  order by tool, check_name, executed_at desc) as latest "
        "where status in ('fail', 'error') and severity = 'error'",
        now=now,
    ):
        found.append(Condition("test_failure", f"{tool}/{check}", "critical",
                               f"{tool} check {check} fails ({failures or 0} rows)"))  # fmt: skip
    # the next two compare with dbt tables, which do not exist before the first transform run
    built = _built(conn, "core.fact_response") and _built(conn, "quarantine.rejected_records")
    held_rows = (
        _rows(
            conn,
            "with held as (select survey_key, count(distinct event_id) as n from quarantine.rejected_records "
            "  where grain = 'response' and severity = 'block' and first_detected_at > :since group by 1), "
            "seen as (select survey_key, count(*) as n from core.fact_response "
            "  where last_received_at > :since group by 1) "
            "select held.survey_key, held.n, held.n + coalesce(seen.n, 0) from held "
            "left join seen on seen.survey_key is not distinct from held.survey_key",
            since=now - timedelta(hours=24),
        )
        if built
        else []
    )
    for survey, held, total in held_rows:
        if survey is None:
            found.append(Condition("quarantine_spike", "unknown_survey", "warn",
                                   f"{held} responses of an unmapped survey are held (R001)"))  # fmt: skip
        elif int(str(held)) > 0.05 * int(str(total)):
            found.append(Condition("quarantine_spike", str(survey), "warn",
                                   f"{survey}: {held} of {total} responses of the last 24 h are held"))  # fmt: skip
    for survey, waiting in _rows(
        conn,
        "select source_survey_id, count(*) from raw.response_event e where e.screen_state = 'pending' "
        "and e.received_at <= :old group by 1",
        old=now - timedelta(minutes=30),
    ):
        found.append(Condition("quarantine_spike", f"pending/{survey}", "critical",
                               f"{waiting} events of survey id {survey} cannot be screened (R001 or no run)"))  # fmt: skip
    purge_rows = (
        _rows(
            conn,
            "with purged as (select survey_key, sum(responses) as n from meta.purged_response_count "
            "  where purge_date >= :day group by 1), "
            "kept as (select survey_key, count(*) as n from core.fact_response "
            "  where submitted_date >= :day group by 1) "
            "select purged.survey_key, purged.n, coalesce(kept.n, 0) from purged "
            "left join kept using (survey_key)",
            day=(now - timedelta(days=1)).date(),
        )
        if built
        else []
    )
    for survey, purged, kept in purge_rows:
        total = int(str(purged)) + int(str(kept))
        if total >= 20 and int(str(purged)) > 0.1 * total:
            found.append(Condition("screener_purge_spike", str(survey), "warn",
                                   f"{survey}: the gate deleted {purged} of {total} responses"))  # fmt: skip
    for path, rejected in _rows(
        conn,
        "select path, count(*) from meta.ingest_rejection where rejected_at > :since and rejected_at <= :now "
        "group by 1 having count(*) > 20",
        since=now - timedelta(minutes=15),
        now=now,
    ):
        found.append(Condition("signature_failures", str(path), "warn",
                               f"{rejected} rejected requests on {path} in 15 minutes"))  # fmt: skip
    for request, requested in _rows(
        conn,
        "select request_id, requested_at from meta.erasure_status "
        "where status <> 'completed' and status <> 'no_match' and requested_at < :old",
        old=now - timedelta(days=7),
    ):
        found.append(Condition("erasure_overdue", str(request), "critical",
                               f"erasure request {request} of {requested:%Y-%m-%d} is not completed"))  # fmt: skip
    return found


def evaluate_alerts(
    engine: Engine, health: list[SourceHealth], send: Send, now: datetime
) -> dict[str, int]:
    """Open, re-send or resolve alerts. A failed delivery leaves `last_notified_at` unset, so the next
    evaluation sends it again."""
    counts = {"opened": 0, "renotified": 0, "resolved": 0, "undelivered": 0}

    def deliver(conn: Connection, alert_id: int, message: str, *, mark: bool = True) -> None:
        try:
            send(message)
        except OSError:
            counts["undelivered"] += 1
            return
        if mark:
            conn.execute(
                text("update meta.alert_event set last_notified_at = :now where alert_id = :id"),
                {"now": now, "id": alert_id},
            )

    with engine.begin() as conn:
        conditions = {
            (c.rule_key, c.scope): c
            for c in _source_conditions(health, now, conn) + _pipeline_conditions(conn, now)
        }
        open_alerts = {
            (row.rule_key, row.scope): row
            for row in conn.execute(
                text("select * from meta.alert_event where resolved_at is null")
            )
        }
        for key, condition in conditions.items():
            alert = open_alerts.get(key)
            if alert is None:
                alert_id = conn.execute(
                    text(
                        "insert into meta.alert_event (rule_key, scope, severity, opened_at, message) "
                        "values (:r, :s, :v, :now, :m) returning alert_id"
                    ),
                    {
                        "r": key[0],
                        "s": key[1],
                        "v": condition.severity,
                        "now": now,
                        "m": condition.message,
                    },
                ).scalar_one()
                counts["opened"] += 1
                deliver(conn, alert_id, f"[{condition.severity}] {key[0]}: {condition.message}")
                continue
            conn.execute(
                text(
                    "update meta.alert_event set severity = :v, message = :m where alert_id = :id"
                ),
                {"v": condition.severity, "m": condition.message, "id": alert.alert_id},
            )
            if alert.last_notified_at is None or now - alert.last_notified_at >= RENOTIFY:
                counts["renotified"] += 1
                deliver(
                    conn,
                    alert.alert_id,
                    f"[{condition.severity}, still open] {key[0]}: {condition.message}",
                )
        for key, alert in open_alerts.items():
            if key not in conditions:
                conn.execute(
                    text("update meta.alert_event set resolved_at = :now where alert_id = :id"),
                    {"now": now, "id": alert.alert_id},
                )
                counts["resolved"] += 1
                deliver(conn, alert.alert_id, f"[resolved] {key[0]}: {alert.scope}", mark=False)
    return counts
