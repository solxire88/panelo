"""SC11 by proxy: a source that stops sending raises an alert, alerts are sent once, re-sent hourly and
resolved, and health_ro can read the status tables and nothing else. The clock is a parameter."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from tests.support.pipeline import dbt, load_config, rows

from health.app import PAGES
from orchestration.monitoring import compute_source_health, evaluate_alerts
from pipeline_common.config.models import load_survey_file

pytestmark = pytest.mark.db

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
CONFIG = load_survey_file(
    Path(__file__).resolve().parents[2] / "config" / "surveys" / "cig_product_test_q1.yml"
)


def add_events(db: Engine, start: datetime, end: datetime, every_minutes: int) -> None:
    with db.begin() as conn:
        at = start
        while at <= end:
            conn.execute(
                text(
                    "insert into raw.response_event (source_system, source_instance, ingest_channel, "
                    "source_survey_id, source_response_id, event_type, dedupe_key, received_at, source_event_at, "
                    "payload, payload_sha256, signature_status, screen_state, screened_at) values "
                    "('formbricks', 'formbricks_main', 'webhook', :s, :r, 'responseFinished', :r, :at, :at, "
                    "'{}', '\\x00', 'valid', 'passed', :at)"
                ),
                {"s": CONFIG.source.survey_ids[0], "r": at.isoformat(), "at": at},
            )
            at += timedelta(minutes=every_minutes)


def run(db: Engine, now: datetime, sent: list[str], *, fail: bool = False) -> dict[str, int]:
    engine = create_engine(db.url, connect_args={"options": "-c role=transform_rw"})

    def send(message: str) -> None:
        if fail:
            raise OSError("down")
        sent.append(message)

    try:
        return evaluate_alerts(engine, compute_source_health(engine, now), send, now)
    finally:
        engine.dispose()


def test_health_works_before_the_first_transform_run(fresh_db: Engine) -> None:
    """A fresh stack runs the monitor before dbt has built anything: events count as waiting."""
    load_config(fresh_db, CONFIG)
    add_events(fresh_db, NOW - timedelta(minutes=60), NOW - timedelta(minutes=50), 5)
    run(fresh_db, NOW, [])
    assert rows(fresh_db, "select status, freshness_minutes from meta.source_health") == [
        ("critical", 60)
    ]


def test_a_silent_source_alerts_once_then_hourly_then_resolves(
    fresh_db: Engine, tmp_path: Path
) -> None:
    db = fresh_db
    load_config(db, CONFIG)
    dbt(db, tmp_path, "build")
    # five weeks of one event every 4 minutes (15 an hour), stopping 30 minutes before NOW
    for week in range(1, 5):
        end = NOW - timedelta(weeks=week)
        add_events(db, end - timedelta(hours=2), end + timedelta(hours=3), 4)
    add_events(db, NOW - timedelta(hours=2), NOW - timedelta(minutes=30), 4)
    dbt(db, tmp_path, "run", "--select", "+int_event_outcome")
    sent: list[str] = []

    with db.begin() as conn:  # so nothing is waiting for a transform: only the silence is wrong
        conn.execute(text("delete from raw.response_event e where not exists "
                          "(select 1 from intermediate.int_event_outcome o where o.event_id = e.event_id)"))  # fmt: skip
    first = run(db, NOW, sent)
    assert first["opened"] == 1
    assert "source_silent" in sent[0]
    assert "formbricks_main/cig_product_test_q1" in sent[0]
    assert rows(db, "select status from meta.source_health") == [("warn",)]

    assert run(db, NOW + timedelta(minutes=5), sent)["renotified"] == 0
    assert run(db, NOW + timedelta(minutes=65), sent)["renotified"] >= 1
    add_events(db, NOW + timedelta(minutes=70), NOW + timedelta(minutes=130), 4)
    with db.begin() as conn:  # processed
        conn.execute(text("delete from meta.source_health"))
    dbt(db, tmp_path, "run", "--full-refresh", "--select", "+int_event_outcome")
    later = run(db, NOW + timedelta(minutes=130), sent)
    assert later["resolved"] >= 1
    assert any(m.startswith("[resolved] source_silent") for m in sent)


def test_an_undelivered_alert_is_sent_again(fresh_db: Engine, tmp_path: Path) -> None:
    db = fresh_db
    load_config(db, CONFIG)
    dbt(db, tmp_path, "build")
    add_events(db, NOW - timedelta(hours=1), NOW - timedelta(hours=1), 1)
    sent: list[str] = []
    assert run(db, NOW, sent, fail=True)["undelivered"] == 1  # it has waited an hour: freshness
    assert run(db, NOW + timedelta(minutes=5), sent)["renotified"] == 1
    assert "freshness_breach" in sent[0]


def test_health_ro_reads_status_only(fresh_db: Engine) -> None:
    allowed = [
        "meta.source_health", "meta.alert_event", "meta.pipeline_run", "meta.quality_check_result",
        "meta.purged_response_count", "meta.erasure_status", "meta.privacy_activity",
    ]  # fmt: skip
    denied = [
        "raw.response_event",
        "privacy.event_respondent",
        "audit.privacy_action",
        "meta.survey_config_version",
    ]
    with fresh_db.connect() as conn:
        for table in allowed:
            assert conn.execute(
                text("select has_table_privilege('health_ro', :t, 'select')"), {"t": table}
            ).scalar()
            assert not conn.execute(
                text("select has_table_privilege('health_ro', :t, 'insert, update, delete')"),
                {"t": table},
            ).scalar()
        for table in denied:
            assert not conn.execute(
                text("select has_schema_privilege('health_ro', split_part(:t, '.', 1), 'usage') "
                     "and has_table_privilege('health_ro', :t, 'select')"), {"t": table}
            ).scalar(), table  # fmt: skip


def test_every_page_query_runs_as_health_ro(fresh_db: Engine, tmp_path: Path) -> None:
    load_config(fresh_db, CONFIG)
    dbt(fresh_db, tmp_path, "build")
    with fresh_db.connect() as conn:
        conn.exec_driver_sql("set role health_ro")
        for _, panels in PAGES.values():
            for panel in panels:
                conn.exec_driver_sql(panel.sql.replace("%", "%%"))
        conn.rollback()
