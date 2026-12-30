"""Apply the age and consent decision to the raw events, as privacy_admin, in one transaction.

For every response that has a pending event this reads the survey's latest config, decides with
`privacy.decision.decide` on the answers of the response's newest event (cumulative), then:

- PASS / not regulated: marks the response's pending events `passed` / `not_regulated`;
- FAIL, or still pending after 24 hours (7 days for a survey no config knows): deletes every raw
  event of the response, and whatever those events already left in the dbt staging tables, then
  counts it.

Counts only go into meta.purged_response_count and audit.privacy_action, never respondent content.
"""

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from pipeline_common.config.models import ConfigError, Question, SurveyConfig, parse_survey
from privacy.banding import apply_band
from privacy.decision import Answers, Verdict, decide, option_key
from privacy.pseudonym import HmacKey, KeyProblem, anonymous_key, respondent_key
from privacy.redact import ENGINE, Redactor

GATE_LOCK = 724_002  # advisory lock key: two gate runs never overlap
TIMEZONE = ZoneInfo("Europe/Paris")  # the deployment timezone (brief section 3)
INCOMPLETE_AFTER = timedelta(hours=24)
UNKNOWN_SURVEY_AFTER = timedelta(days=7)
UNKNOWN_SURVEY = "unknown"
# An event that opens a response; a purged response is counted once, when one of these is deleted.
OPENING_EVENTS = frozenset({"responseCreated", "pulled_row", "file_row", "submit"})
STAGING_TABLES = ("stg_answers_long", "stg_events")  # delete the child table first


@dataclass
class GateReport:
    passed: int = 0
    not_regulated: int = 0
    pending: int = 0
    blocked_without_key: int = 0  # would pass, but cannot be pseudonymized without the key
    pseudonymized: int = 0
    bands_written: int = 0  # banded values (a region, a ten-year age band) written for dbt
    suppressed: int = 0  # responses of erased people: deleted, not counted as purged
    purged: Counter[tuple[str, str]] = field(
        default_factory=Counter
    )  # (survey_key, reason) -> responses counted
    raw_events_deleted: int = 0
    staging_rows_deleted: int = 0
    texts_redacted: int = 0  # free-text answers written to privacy.text_redaction
    redacted_entities: Counter[str] = field(
        default_factory=Counter
    )  # type -> findings, never content

    @property
    def purged_total(self) -> int:
        return sum(self.purged.values())


@dataclass
class _Event:
    event_id: int
    event_type: str
    state: str
    received_at: datetime
    source_event_at: datetime | None
    answers: dict[str, Any]
    created_at: str | None


@dataclass
class _Response:
    system: str
    survey_id: str
    events: list[_Event]
    instance: str = ""
    key: str = ""  # the response id, or a stand-in when the source sent none

    def newest(self) -> _Event:
        floor = datetime.min.replace(tzinfo=UTC)
        return max(
            self.events, key=lambda e: (e.source_event_at or floor, e.received_at, e.event_id)
        )

    def pending(self) -> list[_Event]:
        return [e for e in self.events if e.state == "pending"]


def field_id_on(question: Question, on: date) -> str | None:
    """The source field that carried this question on a local date (renames are dated)."""
    for source in question.source_fields:
        if (source.from_ is None or source.from_ <= on) and (
            source.until is None or on < source.until
        ):
            return source.id
    return None


def verdict_of(
    config: SurveyConfig, answers: dict[str, Any], created_at: str | None, received_at: datetime
) -> Verdict:
    """What the gate would decide on these answers, without writing anything (used by reconciliation pulls)."""
    if not config.regulated or config.screener is None:
        return Verdict.PASS
    event = _Event(0, "pulled_row", "pending", received_at, None, answers, created_at)
    response = _Response(config.source.system, "", [event])
    return decide(config.screener, _answers(config, response))


def latest_configs(conn: Connection) -> dict[tuple[str, str], SurveyConfig]:
    """(source system, source survey id) -> the latest loaded config of that survey."""
    rows = conn.execute(
        text(
            "select distinct on (survey_key) config from meta.survey_config_version "
            "order by survey_key, loaded_at desc, config_version_id desc"
        )
    ).scalars()
    by_survey: dict[tuple[str, str], SurveyConfig] = {}
    for stored in rows:
        try:
            config = parse_survey(stored, source="stored config")
        except ConfigError:
            continue  # an unreadable config maps nothing: its responses stay pending, then expire
        for survey_id in config.source.survey_ids:
            by_survey[(config.source.system, survey_id)] = config
    return by_survey


_PENDING_RESPONSES = text(
    """
    with keyed as (
        select e.*, coalesce(e.source_response_id, 'event:' || e.event_id) as rkey
        from raw.response_event e
    )
    select event_id, source_system, source_instance, source_survey_id, rkey, event_type,
           screen_state, received_at, source_event_at, payload #> '{data,data}' as answers,
           payload #>> '{data,createdAt}' as created_at
    from keyed
    where (source_system, source_instance, source_survey_id, rkey) in (
        select source_system, source_instance, source_survey_id, rkey
        from keyed where screen_state = 'pending'
    )
    order by event_id
    """
)


def _pending_responses(conn: Connection) -> list[_Response]:
    groups: dict[tuple[str, str, str, str], _Response] = {}
    for row in conn.execute(_PENDING_RESPONSES).mappings():
        key = (row["source_system"], row["source_instance"], row["source_survey_id"], row["rkey"])
        response = groups.setdefault(
            key,
            _Response(
                row["source_system"],
                row["source_survey_id"],
                [],
                instance=row["source_instance"],
                key=row["rkey"],
            ),
        )
        answers = row["answers"] if isinstance(row["answers"], dict) else {}
        response.events.append(
            _Event(
                row["event_id"],
                row["event_type"],
                row["screen_state"],
                row["received_at"],
                row["source_event_at"],
                answers,
                row["created_at"],
            )
        )
    return list(groups.values())


def _local_date(created_at: str | None, fallback: datetime) -> date:
    try:
        moment = (
            datetime.fromisoformat(created_at.replace("Z", "+00:00")) if created_at else fallback
        )
    except ValueError:
        moment = fallback
    return moment.astimezone(TIMEZONE).date()


def _answers(config: SurveyConfig, response: _Response) -> Answers:
    assert config.screener is not None  # noqa: S101 (validation guarantees it for a regulated survey)
    newest = response.newest()
    on = _local_date(newest.created_at, newest.received_at)
    texts: dict[str, str | None] = {}
    for role, question_key in (
        ("consent", config.screener.consent_field),
        ("age", config.screener.age_field),
    ):
        question = config.question(question_key)
        field_id = field_id_on(question, on) if question else None
        value = newest.answers.get(field_id) if field_id else None
        texts[role] = value if isinstance(value, str) else None
    return Answers(
        consent=option_key(config, config.screener.consent_field, texts["consent"]),
        age=option_key(config, config.screener.age_field, texts["age"]),
    )


def identity_source(config: SurveyConfig, canonical: str) -> tuple[str | None, str]:
    """(source field id, normalization) of an identity field: a hidden field, or a pii field to hash."""
    pii_field = config.pii.field(canonical) if config.pii else None
    if pii_field is not None and pii_field.action == "hmac":
        return pii_field.source_field, pii_field.normalize
    return config.hidden_fields.get(canonical), "trim_lower"


def _identity(config: SurveyConfig, response: _Response) -> tuple[str, str] | None:
    """(value, normalization) of a response's identity: the first identity field with a value, in
    priority order."""
    if config.respondent is None:
        return None
    newest = response.newest()
    for canonical in config.respondent.identity_fields:
        field_id, normalization = identity_source(config, canonical)
        value = newest.answers.get(field_id) if field_id else None
        if isinstance(value, str) and value.strip():
            return value, normalization
    return None


def _band_rows(config: SurveyConfig, response: _Response) -> list[dict[str, Any]]:
    """The band of every `pii.fields` entry with action band, per pending event that carries the field."""
    rows: list[dict[str, Any]] = []
    for pii_field in config.pii.fields if config.pii else []:
        if pii_field.action != "band" or pii_field.band is None:
            continue
        for event in response.pending():
            value = event.answers.get(pii_field.source_field)
            if isinstance(value, str | int) and str(value).strip():
                rows.append(
                    {
                        "event_id": event.event_id,
                        "canonical": pii_field.canonical,
                        "kind": pii_field.band,
                        "band": apply_band(pii_field.band, value),
                    }
                )
    return rows


def _respondent_rows(
    config: SurveyConfig, response: _Response, key: HmacKey, system: str, instance: str
) -> list[dict[str, Any]]:
    """One respondent key per event, all the same for the response."""
    identity = _identity(config, response)
    if identity is not None:
        value, basis = respondent_key(key, identity[0], normalization=identity[1]), "panelist_id"
    else:  # no identity value: one key per response, so its events still group together
        value, basis = (
            anonymous_key(key, system, instance, response.survey_id, response.key),
            "anonymous",
        )
    return [
        {"event_id": e.event_id, "key": value, "basis": basis, "version": key.version}
        for e in response.pending()
    ]


def ensure_key_registered(conn: Connection, key: HmacKey) -> None:
    """Record the key version and fingerprint, or refuse a key that is not the one on record."""
    known = conn.execute(
        text("select fingerprint from privacy.hmac_key_registry where key_version = :v"),
        {"v": key.version},
    ).scalar()
    if known is None:
        conn.execute(
            text(
                "insert into privacy.hmac_key_registry (key_version, fingerprint) values (:v, :f)"
            ),
            {"v": key.version, "f": key.fingerprint},
        )
    elif known != key.fingerprint:
        raise KeyProblem(
            f"the key for version {key.version} is not the one on record (fingerprint differs): "
            "refusing to pseudonymize with it"
        )


def screen(
    engine: Engine,
    hmac_key: HmacKey | None,
    *,
    now: datetime | None = None,
    actor: str = "screen_and_pseudonymize",
    run_id: str | None = None,
    redactor: Redactor | None = None,
) -> GateReport:
    """Screen every pending response. Without the key nothing can pass (it would be passed without a
    pseudonym), but what must be deleted still is: a minor is never kept because a secret is missing."""
    now = now or datetime.now(UTC)
    report = GateReport()
    with engine.begin() as conn:
        conn.execute(text("select pg_advisory_xact_lock(:k)"), {"k": GATE_LOCK})
        configs = latest_configs(conn)
        if hmac_key is not None:
            ensure_key_registered(conn, hmac_key)

        mark: dict[str, list[int]] = defaultdict(list)  # new screen_state -> event ids
        respondents: list[dict[str, Any]] = []
        bands: list[dict[str, Any]] = []
        purge: list[tuple[str, str, _Response]] = []  # (survey_key, reason, response)

        suppressed_keys = set(
            conn.execute(text("select identifier_hmac from privacy.suppression")).scalars()
        )
        suppressed: list[tuple[str, str, _Response]] = []
        admitted: list[tuple[SurveyConfig, _Response]] = []

        def admit(config: SurveyConfig, response: _Response, state: str) -> bool:
            if hmac_key is None:
                report.blocked_without_key += 1
                report.pending += 1
                return False
            keyed = _respondent_rows(config, response, hmac_key, response.system, response.instance)
            if keyed[0]["key"] in suppressed_keys:
                # an erased person's response arriving again: deleted, never analysed, not a "purge"
                suppressed.append((config.survey_key, "suppressed", response))
                report.suppressed += 1
                return False
            mark[state] += [e.event_id for e in response.pending()]
            respondents.extend(keyed)
            bands.extend(_band_rows(config, response))
            admitted.append((config, response))
            return True

        for response in _pending_responses(conn):
            config = configs.get((response.system, response.survey_id))
            oldest = min(e.received_at for e in response.pending())
            if config is None:  # a survey nobody configured: cannot be screened, so it cannot pass
                if now - oldest >= UNKNOWN_SURVEY_AFTER:
                    purge.append((UNKNOWN_SURVEY, "screener_incomplete", response))
                else:
                    report.pending += 1
                continue
            if not config.regulated:
                report.not_regulated += admit(config, response, "not_regulated")
                continue
            verdict = decide(config.screener, _answers(config, response))  # type: ignore[arg-type]
            if verdict is Verdict.PASS:
                report.passed += admit(config, response, "passed")
            elif verdict in (Verdict.NO_CONSENT, Verdict.UNDERAGE):
                purge.append((config.survey_key, verdict.value, response))
            elif now - oldest >= INCOMPLETE_AFTER:
                purge.append((config.survey_key, "screener_incomplete", response))
            else:
                report.pending += 1

        # the respondent keys and the screening marks are written together: no event is passed without one
        if respondents:
            conn.execute(
                text(
                    "insert into privacy.event_respondent "
                    "(event_id, respondent_key, identity_basis, key_version) "
                    "values (:event_id, :key, :basis, :version)"
                ),
                respondents,
            )
            report.pseudonymized += len(respondents)
        if bands:
            conn.execute(
                text(
                    "insert into privacy.event_band (event_id, canonical, band_kind, band) "
                    "values (:event_id, :canonical, :kind, :band)"
                ),
                bands,
            )
            report.bands_written += len(bands)
        for state, ids in mark.items():
            conn.execute(
                text(
                    "update raw.response_event set screen_state = :state, screened_at = :now "
                    "where event_id = any(:ids) and screen_state = 'pending'"
                ),
                {"state": state, "now": now, "ids": ids},
            )
        if redactor is not None and admitted:
            _redact(conn, redactor, admitted, report)
        if suppressed:
            _purge(conn, suppressed, report, count=False)
        if purge:
            _purge(conn, purge, report)
        if purge or suppressed:
            _record(conn, report, now, actor, run_id)
    return report


def free_text_field_ids(config: SurveyConfig) -> list[str]:
    """Every source field id (under any date) that carries a free-text question."""
    return [
        source.id
        for question in config.questions
        if question.type == "free_text"
        for source in question.source_fields
    ]


def _redact(
    conn: Connection,
    redactor: Redactor,
    admitted: list[tuple[SurveyConfig, _Response]],
    report: GateReport,
) -> None:
    """Redact the free text of the responses that just passed and keep the result for dbt.

    The key is the answer's source ids plus the md5 of the text, so an edited answer gets a new row and
    a text seen again (every later event of the response repeats it) is redacted once.
    """
    rows: dict[tuple[str, ...], dict[str, Any]] = {}
    for config, response in admitted:
        for event in response.pending():
            for field_id in free_text_field_ids(config):
                value = event.answers.get(field_id)
                if not isinstance(value, str) or not value.strip():
                    continue
                digest = hashlib.md5(value.encode(), usedforsecurity=False).hexdigest()
                key = (response.system, response.instance, response.survey_id, response.key)
                if (*key, field_id, digest) in rows:
                    continue
                done = redactor.redact(value)
                report.texts_redacted += 1
                report.redacted_entities.update(done.counts)
                rows[(*key, field_id, digest)] = {
                    "system": response.system,
                    "instance": response.instance,
                    "survey": response.survey_id,
                    "response": response.key,
                    "field": field_id,
                    "md5": digest,
                    "text": done.text,
                    "counts": json.dumps(done.counts, sort_keys=True),
                    "engine": ENGINE,
                }
    if rows:
        conn.execute(
            text(
                """
                insert into privacy.text_redaction
                  (source_system, source_instance, source_survey_id, source_response_id,
                   source_field_id, text_md5, redacted_text, entity_counts, engine)
                values (:system, :instance, :survey, :response, :field, :md5, :text,
                        cast(:counts as jsonb), :engine)
                on conflict do nothing
                """
            ),
            list(rows.values()),
        )


def _purge(
    conn: Connection,
    purge: list[tuple[str, str, _Response]],
    report: GateReport,
    *,
    count: bool = True,
) -> None:
    all_ids = [e.event_id for _, _, response in purge for e in response.events]
    # what a response that PASSED earlier left in the dbt layers goes first (child table first)
    for table in STAGING_TABLES:
        exists = conn.execute(
            text("select to_regclass(:name) is not null"), {"name": f"staging.{table}"}
        ).scalar()
        if exists:
            result = conn.execute(
                text(f"delete from staging.{table} where event_id = any(:ids)"),  # noqa: S608 (fixed names)
                {"ids": all_ids},
            )
            report.staging_rows_deleted += result.rowcount
    result = conn.execute(
        text("delete from raw.response_event where event_id = any(:ids)"), {"ids": all_ids}
    )
    report.raw_events_deleted += result.rowcount
    for survey_key, reason, response in purge:
        # counted once per response, when its opening event is among the deleted ones: a late
        # event of an already purged response fails again but is not counted a second time
        if count and any(e.event_type in OPENING_EVENTS for e in response.events):
            report.purged[(survey_key, reason)] += 1


def _record(
    conn: Connection, report: GateReport, now: datetime, actor: str, run_id: str | None
) -> None:
    purge_date = now.astimezone(TIMEZONE).date()
    for (survey_key, reason), count in report.purged.items():
        conn.execute(
            text(
                """
                insert into meta.purged_response_count (purge_date, survey_key, reason, responses)
                values (:d, :s, :r, :n)
                on conflict (purge_date, survey_key, reason)
                do update set responses = meta.purged_response_count.responses + excluded.responses
                """
            ),
            {"d": purge_date, "s": survey_key, "r": reason, "n": count},
        )
    by_reason: Counter[str] = Counter()
    for (_, reason), count in report.purged.items():
        by_reason[reason] += count
    conn.execute(
        text(
            """
            insert into audit.privacy_action
              (action_type, actor, target, rows_affected, started_at, finished_at, run_id)
            values ('screen_purge', :actor, cast(:target as jsonb), cast(:rows as jsonb),
                    :started, now(), :run)
            """
        ),
        {
            "actor": actor,
            "target": _json(
                {
                    "responses_purged": report.purged_total,
                    "by_reason": dict(by_reason),
                    "responses_suppressed": report.suppressed,
                    "responses_passed": report.passed,
                    "responses_pending": report.pending,
                }
            ),
            "rows": _json(
                {
                    "raw.response_event": report.raw_events_deleted,
                    "staging": report.staging_rows_deleted,
                }
            ),
            "started": now,
            "run": run_id,
        },
    )


def _json(value: dict[str, Any]) -> str:
    import json

    return json.dumps(value, sort_keys=True)
