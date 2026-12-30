"""The pull and the reconciliation of every configured survey (run by Dagster).

`reader` reads state (configs, cursor, what raw already holds); `writer` is `ingest_rw`. Reports hold
counts only.
"""

from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Engine

from connectors.envelope import Response, SourceError
from connectors.formbricks import FormbricksClient
from connectors.google_forms import GoogleFormsClient, service_account_token
from connectors.limesurvey import LimeSurveyClient
from connectors.sync import SyncReport, pages, write_page
from pipeline_common.config.models import SurveyConfig
from pipeline_common.config.sources import SourceConfig
from privacy.gate import latest_configs


class Lister(Protocol):
    def responses(self, survey_id: str) -> Iterable[Response]: ...


ClientFactory = Callable[[SourceConfig], AbstractContextManager[Lister]]


@dataclass
class JobReport:
    surveys: dict[str, SyncReport] = field(default_factory=dict)  # "<survey_key>:<source id>"
    missing_in_raw: dict[str, int] = field(default_factory=dict)  # reconciliation gap, rows written
    errors: list[str] = field(default_factory=list)


def read_secret(secrets_dir: Path, name: str | None) -> str:
    if not name:
        raise SourceError("the source config names no secret")
    try:
        value = (secrets_dir / name).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise SourceError(f"secret {name} cannot be read") from error
    if not value:
        raise SourceError(f"secret {name} is empty")
    return value


def client_factory(secrets_dir: Path) -> ClientFactory:
    @contextmanager
    def build(source: SourceConfig) -> Iterator[Lister]:
        if source.system == "limesurvey":
            password = read_secret(secrets_dir, source.password_secret)
            with LimeSurveyClient(source, password) as client:
                yield client
        elif source.system == "formbricks":
            yield FormbricksClient(source, read_secret(secrets_dir, source.api_key_secret))
        elif source.system == "google_forms":
            token = service_account_token(read_secret(secrets_dir, source.service_account_secret))
            yield GoogleFormsClient(source, token)
        else:
            raise SourceError(f"source system {source.system} cannot be pulled")

    return build


def _targets(
    reader: Engine, sources: dict[str, SourceConfig], systems: set[str]
) -> Iterator[tuple[SurveyConfig, SourceConfig, str]]:
    with reader.connect() as conn:
        configs = latest_configs(conn)
    for (system, survey_id), config in sorted(configs.items()):
        if system not in systems or config.status != "active":
            continue
        source = sources.get(config.source.instance)
        if source is None or source.system != system:
            continue
        yield config, source, survey_id


def _cursor(reader: Engine, config: SurveyConfig, survey_id: str) -> int:
    with reader.connect() as conn:
        value = conn.execute(
            text(
                "select max(cursor_to::bigint) from raw.ingest_batch where source_instance = :i "
                "and source_survey_id = :s and channel = 'pull' and status = 'succeeded' "
                "and cursor_to ~ '^[0-9]+$'"
            ),
            {"i": config.source.instance, "s": survey_id},
        ).scalar()
    return int(value or 0)


def pull_limesurvey(
    reader: Engine,
    writer: Engine,
    sources: dict[str, SourceConfig],
    factory: ClientFactory,
    *,
    now: datetime | None = None,
) -> JobReport:
    """Every completed response after the cursor, plus the last `lookback_responses` ids again (a response
    that started earlier can be completed later); the second group is screened before it is written."""
    now = now or datetime.now(UTC)
    report = JobReport()
    for config, source, survey_id in _targets(reader, sources, {"limesurvey"}):
        if config.source.ingest != "pull":
            continue
        name = f"{config.survey_key}:{survey_id}"
        result = report.surveys.setdefault(name, SyncReport())
        cursor = _cursor(reader, config, survey_id)
        try:
            with factory(source) as client:
                first = max(1, cursor - source.lookback_responses + 1)
                rows = client.responses(survey_id, first)  # type: ignore[call-arg]
                for page in pages(rows):
                    old = [r for r in page if int(r.response_id) <= cursor]
                    new = [r for r in page if int(r.response_id) > cursor]
                    if old:
                        write_page(writer, config, survey_id, old, report=result,
                                   received_at=now, screen_first=True, cursor=False)  # fmt: skip
                    if new:
                        write_page(writer, config, survey_id, new, report=result,
                                   received_at=now, screen_first=False)  # fmt: skip
        except SourceError as error:
            report.errors.append(f"{name}: {error}")
    return report


def _known(reader: Engine, config: SurveyConfig, survey_id: str) -> dict[str, datetime | None]:
    """response id -> newest source time raw holds, for the responses of one source survey."""
    with reader.connect() as conn:
        rows = conn.execute(
            text(
                "select source_response_id, max(source_event_at) from raw.response_event "
                "where source_instance = :i and source_survey_id = :s group by 1"
            ),
            {"i": config.source.instance, "s": survey_id},
        ).all()
    return {str(row[0]): row[1] for row in rows}


# Google Forms: Code.gs sends FormResponse.getId(), the API returns its own responseId; that the two are equal
# has not been checked on a live form, so a response submitted at the same moment also counts as held.
SAME_SUBMISSION = timedelta(seconds=2)


def _is_missing(
    response: Response, known: dict[str, datetime | None], times: list[datetime]
) -> bool:
    if response.response_id in known:
        held = known[response.response_id]
        return held is not None and response.updated_at > held
    at = bisect_left(times, response.updated_at - SAME_SUBMISSION)
    return not (at < len(times) and times[at] <= response.updated_at + SAME_SUBMISSION)


def reconcile(
    reader: Engine,
    writer: Engine,
    sources: dict[str, SourceConfig],
    factory: ClientFactory,
    *,
    now: datetime | None = None,
) -> JobReport:
    """Read every response of each survey with `reconcile: daily` and write the missing or newer ones."""
    now = now or datetime.now(UTC)
    report = JobReport()
    for config, source, survey_id in _targets(
        reader, sources, {"limesurvey", "formbricks", "google_forms"}
    ):
        if config.source.reconcile != "daily":
            continue
        name = f"{config.survey_key}:{survey_id}"
        result = report.surveys.setdefault(name, SyncReport())
        known = _known(reader, config, survey_id)
        try:
            with factory(source) as client:
                times = sorted(t for t in known.values() if t is not None)
                missing = (
                    r
                    for r in client.responses(survey_id)
                    if _is_missing(
                        r, known, times if config.source.system == "google_forms" else []
                    )
                )
                for page in pages(missing):
                    write_page(writer, config, survey_id, page, report=result,
                               received_at=now, screen_first=True, cursor=False)  # fmt: skip
        except SourceError as error:
            report.errors.append(f"{name}: {error}")
        report.missing_in_raw[name] = result.inserted
    return report
