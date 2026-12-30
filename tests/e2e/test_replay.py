"""SC4: rebuilding every layer from raw gives identical row counts and per-table checksums, after two
incremental builds (so incremental and full results are compared)."""

from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from tests.support.pipeline import dbt, load_config, rows, send_batch

from pipeline_common.replay import checksums, replay

pytestmark = pytest.mark.db


def test_full_replay_is_deterministic(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=3, count=40, defects=frozenset({"quality"}))
    dbt(db, tmp_path, "build")
    send_batch(db, secrets_dir, tmp_path, seed=4, count=20, scenarios=frozenset({"rename"}),
               start="2026-01-20T00:00:00Z", span_days=30)  # fmt: skip
    dbt(db, tmp_path, "build")

    assert replay(db, lambda: dbt(db, tmp_path, "build", "--full-refresh")) == []
    assert rows(db, "select count(distinct build_id) from meta.table_checksum") == [(2,)]


def test_a_changed_table_is_reported(fresh_db: Engine, secrets_dir: Path, tmp_path: Path) -> None:
    db = fresh_db
    load_config(db)
    send_batch(db, secrets_dir, tmp_path, seed=3, count=5)
    dbt(db, tmp_path, "build")

    def tamper() -> None:
        with db.begin() as conn:
            conn.exec_driver_sql("update core.fact_response set language = 'xx'")

    (line,) = replay(db, tamper)
    assert line.startswith("core.fact_response")
    assert "different content" in line
    with db.connect() as conn:
        assert checksums(conn)
