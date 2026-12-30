"""SC7 by proxy: the LimeSurvey example study runs on the same code with only a survey file and a source
file. A fake RemoteControl server stands in for LimeSurvey; the real loader, gate and dbt run."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from tests.support.fake_limesurvey import FakeLimeSurvey
from tests.support.pipeline import ROOT, dbt, load_config, rows, run_gate

from connectors.jobs import pull_limesurvey, reconcile
from connectors.limesurvey import LimeSurveyClient
from pipeline_common.config.models import load_survey_file
from pipeline_common.config.sources import SourceConfig

pytestmark = pytest.mark.db

CONFIG = ROOT / "config" / "examples" / "limesurvey_ihut.yml"


def as_role(db: Engine, role: str) -> Engine:
    return create_engine(db.url, connect_args={"options": f"-c role={role}"})


def harness(db: Engine, server: FakeLimeSurvey):  # type: ignore[no-untyped-def]
    source = SourceConfig(
        instance="limesurvey_main",
        system="limesurvey",
        base_url="http://ls.test/rc",
        username="ro",
        password_secret="pw",  # noqa: S106 (a name)
        lookback_responses=5,
    )

    @contextmanager
    def factory(config: SourceConfig) -> Iterator[LimeSurveyClient]:
        with LimeSurveyClient(config, server.password, http=server.client()) as client:
            yield client

    sources = {source.instance: source}
    reader, writer = as_role(db, "transform_rw"), as_role(db, "ingest_rw")
    return lambda job: job(reader, writer, sources, factory)


def test_pull_screen_transform_and_never_count_twice(fresh_db: Engine, tmp_path: Path) -> None:
    db = fresh_db
    load_config(db, load_survey_file(CONFIG))
    server = FakeLimeSurvey()
    for i in range(1, 8):
        server.add(i, comment="Nice. Write me at bob@example.com" if i == 1 else "")
    server.add(8, age="Under 18")
    server.add(9, consent="No", age="", liking="")
    run = harness(db, server)

    first = run(pull_limesurvey)
    assert first.errors == []
    assert sum(r.inserted for r in first.surveys.values()) == 9
    # tracking columns are never stored
    assert rows(
        db, "select count(*) from raw.response_event where payload::text ~ '192\\.0\\.2|tok-secret'"
    ) == [(0,)]

    report = run_gate(db)
    assert report.purged_total == 2
    dbt(db, tmp_path, "build")
    assert rows(db, "select count(*) from core.fact_response") == [(7,)]
    assert rows(db, "select count(*) from marts.mart_survey__coffee_ihut_q2") == [(7,)]
    assert rows(
        db,
        "select answer_value_numeric from core.fact_answer where question_key = 'overall_liking' limit 1",
    ) == [(7,)]
    assert rows(db, "select answer_text from core.fact_answer_text") == [
        ("Nice. Write me at <EMAIL_ADDRESS>",)
    ]

    # the next pull re-reads the lookback window: nothing new, the purged ones are neither written nor counted
    again = run(pull_limesurvey)
    assert sum(r.inserted for r in again.surveys.values()) == 0
    assert run_gate(db).purged_total == 0
    assert rows(db, "select sum(responses) from meta.purged_response_count") == [(2,)]

    # a new response after the cursor is picked up
    server.add(10)
    assert sum(r.inserted for r in run(pull_limesurvey).surveys.values()) == 1

    # reconciliation reads everything again: raw already holds it all, and the purged ones stay out
    found = run(reconcile)
    assert found.errors == []
    assert sum(r.inserted for r in found.surveys.values()) == 0
    assert run_gate(db).purged_total == 0


def test_reconciliation_writes_what_raw_is_missing_and_screens_first(fresh_db: Engine) -> None:
    db = fresh_db
    load_config(db, load_survey_file(CONFIG))
    server = FakeLimeSurvey()
    server.add(1)
    server.add(2, age="Under 18")
    run = harness(db, server)
    report = run(reconcile)
    assert report.missing_in_raw == {"coffee_ihut_q2:482913": 1}
    assert sum(r.screened_out for r in report.surveys.values()) == 1
    assert rows(db, "select count(*) from raw.response_event") == [(1,)]
    assert run(reconcile).missing_in_raw == {"coffee_ihut_q2:482913": 0}


def test_a_wrong_password_is_reported_without_it() -> None:
    server = FakeLimeSurvey()
    client = LimeSurveyClient(
        SourceConfig(instance="x", system="limesurvey", base_url="http://ls.test/rc", username="u",
                     password_secret="p"),  # noqa: S106
        "wrong-password",
        http=server.client(),
    )  # fmt: skip
    with pytest.raises(Exception, match="refused the login") as error, client:
        pass
    assert "wrong-password" not in str(error.value)
