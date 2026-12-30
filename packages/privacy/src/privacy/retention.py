"""Retention tokenization: after `retention.raw_pii_days` raw keeps no plaintext personal data.

For every screened event older than the threshold the payload's identity fields (the hidden fields a survey
config lists under `respondent.identity_fields`) become `hmac:v<version>:<hex>`, the same keyed value as the
respondent key, and every free-text answer becomes its redacted text. The row is then marked `tokenized`.
Reprocessing still works: the models never read the identity field (the gate already turned it into
`privacy.event_respondent`) and the redacted text is what they read for comments anyway. The staging tables
copy comments from raw, so they get the redacted text too, and privacy.text_redaction gets a row keyed on the
redacted text itself (a rebuild reads it from the tokenized raw and must find it).

Pending events are never touched (the gate has not read them yet), and an event is changed in full or not at
all. Counts go to audit.privacy_action; no value does.
"""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from pipeline_common.config.models import SurveyConfig
from privacy.banding import apply_band
from privacy.gate import GATE_LOCK, free_text_field_ids, identity_source, latest_configs
from privacy.pseudonym import HmacKey, respondent_key
from privacy.redact import ENGINE, Redactor

DEFAULT_RAW_PII_DAYS = 30
TOKEN_PREFIX = "hmac:v"  # noqa: S105 (a prefix, not a secret)


@dataclass
class RetentionReport:
    events_tokenized: int = 0
    identity_values: int = 0
    texts_replaced: int = 0
    skipped_no_config: int = 0
    by_survey: Counter[str] = field(default_factory=Counter)


def raw_pii_days(config: SurveyConfig) -> int:
    return config.retention.raw_pii_days if config.retention else DEFAULT_RAW_PII_DAYS


def identity_field_ids(config: SurveyConfig) -> list[tuple[str, str]]:
    """(source field id, normalization) of every identity field of the survey."""
    if config.respondent is None:
        return []
    found = [identity_source(config, name) for name in config.respondent.identity_fields]
    return [(field_id, normalization) for field_id, normalization in found if field_id]


def redact_missing(
    engine: Engine, redactor: Redactor, *, limit: int = 5000, run_id: str | None = None
) -> int:
    """Redact free text that passed the gate before redaction existed (or whose row was lost).

    The gate redacts a response when it passes; responses screened earlier have no row in
    privacy.text_redaction, so their comments would never reach core.fact_answer_text. This finds them
    (still plaintext in raw: tokenized events already carry their redacted text) and redacts up to `limit`
    answers per call. It is cheap when nothing is missing. Returns how many answers it redacted.
    """
    done = 0
    with engine.begin() as conn:
        conn.execute(text("select pg_advisory_xact_lock(:k)"), {"k": GATE_LOCK})
        configs = latest_configs(conn)
        existing = {
            tuple(row)
            for row in conn.execute(
                text(
                    "select source_system, source_instance, source_survey_id, source_response_id, "
                    "source_field_id, text_md5 from privacy.text_redaction"
                )
            )
        }
        events = conn.execute(
            text(
                """
                select source_system, source_instance, source_survey_id,
                       coalesce(source_response_id, 'event:' || event_id), payload #> '{data,data}'
                from raw.response_event
                where pii_state = 'plaintext' and screen_state in ('passed', 'not_regulated')
                order by event_id
                """
            )
        )
        for system, instance, survey_id, response_id, answers in events:
            config = configs.get((system, survey_id))
            if config is None or not isinstance(answers, dict):
                continue
            for field_id in free_text_field_ids(config):
                value = answers.get(field_id)
                if not isinstance(value, str) or not value.strip():
                    continue
                digest = hashlib.md5(value.encode(), usedforsecurity=False).hexdigest()
                key = (system, instance, survey_id, response_id, field_id, digest)
                if key in existing:
                    continue
                if done >= limit:
                    return done
                result = redactor.redact(value)
                conn.execute(
                    text(
                        """
                        insert into privacy.text_redaction
                          (source_system, source_instance, source_survey_id, source_response_id,
                           source_field_id, text_md5, redacted_text, entity_counts, engine)
                        values (:s, :i, :v, :r, :f, :md5, :t, cast(:counts as jsonb), :engine)
                        on conflict do nothing
                        """
                    ),
                    {"s": system, "i": instance, "v": survey_id, "r": response_id, "f": field_id,
                     "md5": digest, "t": result.text, "counts": json.dumps(result.counts, sort_keys=True),
                     "engine": ENGINE},
                )  # fmt: skip
                existing.add(key)
                done += 1
    return done


def tokenize_old_events(
    engine: Engine,
    key: HmacKey,
    redactor: Redactor,
    *,
    now: datetime | None = None,
    actor: str = "retention_tokenize",
    run_id: str | None = None,
) -> RetentionReport:
    now = now or datetime.now(UTC)
    report = RetentionReport()
    with engine.begin() as conn:
        conn.execute(text("select pg_advisory_xact_lock(:k)"), {"k": GATE_LOCK})
        configs = latest_configs(conn)
        redactions = {
            tuple(row[:6]): row[6]
            for row in conn.execute(
                text(
                    "select source_system, source_instance, source_survey_id, source_response_id, "
                    "source_field_id, text_md5, redacted_text from privacy.text_redaction"
                )
            )
        }
        events = conn.execute(
            text(
                """
                select event_id, source_system, source_instance, source_survey_id,
                       coalesce(source_response_id, 'event:' || event_id), received_at,
                       payload #> '{data,data}'
                from raw.response_event
                where pii_state = 'plaintext' and screen_state in ('passed', 'not_regulated')
                order by event_id
                """
            )
        ).all()
        for event_id, system, instance, survey_id, response_id, received_at, answers in events:
            config = configs.get((system, survey_id))
            if config is None:
                report.skipped_no_config += 1
                continue
            if received_at > now - timedelta(days=raw_pii_days(config)):
                continue
            changed = dict(answers) if isinstance(answers, dict) else {}
            identities = _tokenize_identities(config, key, changed)
            ids = (system, instance, survey_id, response_id)
            replaced = _replace_texts(config, redactor, changed, redactions, ids)
            texts = len(replaced)
            conn.execute(
                text(
                    "update raw.response_event "
                    "set payload = jsonb_set(payload, '{data,data}', cast(:answers as jsonb)), "
                    "pii_state = 'tokenized', pii_tokenized_at = :now "
                    "where event_id = :id and pii_state = 'plaintext'"
                ),
                {"answers": json.dumps(changed), "now": now, "id": event_id},
            )
            _clean_derived_copies(conn, event_id, ids, replaced)
            report.events_tokenized += 1
            report.identity_values += identities
            report.texts_replaced += texts
            report.by_survey[config.survey_key] += 1
        if report.events_tokenized or report.skipped_no_config:
            _record(conn, report, now, actor, run_id)
    return report


def _tokenize_identities(config: SurveyConfig, key: HmacKey, answers: dict[str, Any]) -> int:
    """Identity and hashed pii fields become tokens, banded ones their band, dropped ones disappear."""
    changed = 0
    hashed = [(f, n) for f, n in identity_field_ids(config)]
    for pii_field in config.pii.fields if config.pii else []:
        if pii_field.action == "hmac":
            hashed.append((pii_field.source_field, pii_field.normalize))
        elif pii_field.action == "drop" and pii_field.source_field in answers:
            del answers[pii_field.source_field]
            changed += 1
        elif pii_field.action == "band" and pii_field.band and pii_field.source_field in answers:
            answers[pii_field.source_field] = apply_band(
                pii_field.band, answers[pii_field.source_field]
            )
            changed += 1
    for field_id, normalization in hashed:
        value = answers.get(field_id)
        if isinstance(value, str) and value.strip() and not value.startswith(TOKEN_PREFIX):
            token = respondent_key(key, value, normalization=normalization)
            answers[field_id] = f"{TOKEN_PREFIX}{key.version}:{token}"
            changed += 1
    return changed


def _replace_texts(
    config: SurveyConfig,
    redactor: Redactor,
    answers: dict[str, Any],
    redactions: dict[tuple[Any, ...], str],
    ids: tuple[str, str, str, str],
) -> dict[str, str]:
    """Replace each free-text answer in `answers` by its redacted text; returns field id -> redacted."""
    replaced: dict[str, str] = {}
    for field_id in free_text_field_ids(config):
        value = answers.get(field_id)
        if not isinstance(value, str) or not value.strip():
            continue
        digest = hashlib.md5(value.encode(), usedforsecurity=False).hexdigest()
        redacted = redactions.get((*ids, field_id, digest)) or redactor.redact(value).text
        answers[field_id] = replaced[field_id] = redacted
    return replaced


def _clean_derived_copies(
    conn: Any, event_id: int, ids: tuple[str, str, str, str], replaced: dict[str, str]
) -> None:
    """The redacted text goes to the redaction table (keyed on itself) and over the staging copies."""
    for field_id, redacted in replaced.items():
        digest = hashlib.md5(redacted.encode(), usedforsecurity=False).hexdigest()
        conn.execute(
            text(
                """
                insert into privacy.text_redaction
                  (source_system, source_instance, source_survey_id, source_response_id,
                   source_field_id, text_md5, redacted_text, engine)
                values (:s, :i, :v, :r, :f, :md5, :t, :engine)
                on conflict do nothing
                """
            ),
            {"s": ids[0], "i": ids[1], "v": ids[2], "r": ids[3], "f": field_id,
             "md5": digest, "t": redacted, "engine": ENGINE},
        )  # fmt: skip
        if _exists(conn, "staging.stg_answers_long"):
            conn.execute(
                text(
                    "update staging.stg_answers_long set raw_value = to_jsonb(cast(:t as text)), "
                    "raw_value_text = :t where event_id = :id and source_field_id = :f"
                ),
                {"t": redacted, "id": event_id, "f": field_id},
            )
        if _exists(conn, "staging.stg_events"):
            conn.execute(
                text(
                    "update staging.stg_events set answers = answers || "
                    "jsonb_build_object(cast(:f as text), cast(:t as text)) "
                    "where event_id = :id and answers ? cast(:f as text)"
                ),
                {"t": redacted, "id": event_id, "f": field_id},
            )


def _exists(conn: Any, table: str) -> bool:
    return bool(
        conn.execute(text("select to_regclass(:name) is not null"), {"name": table}).scalar()
    )


def _record(
    conn: Any, report: RetentionReport, now: datetime, actor: str, run_id: str | None
) -> None:
    conn.execute(
        text(
            """
            insert into audit.privacy_action
              (action_type, actor, target, rows_affected, started_at, finished_at, run_id)
            values ('retention_tokenize', :actor, cast(:target as jsonb), cast(:rows as jsonb),
                    :started, now(), :run)
            """
        ),
        {
            "actor": actor,
            "target": json.dumps(
                {
                    "by_survey": dict(report.by_survey),
                    "skipped_no_config": report.skipped_no_config,
                },
                sort_keys=True,
            ),
            "rows": json.dumps(
                {
                    "raw.response_event": report.events_tokenized,
                    "identity_values": report.identity_values,
                    "texts_replaced": report.texts_replaced,
                },
                sort_keys=True,
            ),
            "started": now,
            "run": run_id,
        },
    )
