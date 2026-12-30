"""Load validated survey configs into the meta tables, in one transaction.

The history table gets a row only when a config's hash changes. The three derived tables
(question_version, field_map, scale_label_map) are rebuilt from the LATEST config of every survey,
so dbt reads them and never reads YAML. Scale keys are stored as "<survey_key>:<scale>" because
the label map has no survey column and two surveys may reuse a scale name.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from pipeline_common.config.models import (
    METRIC,
    ConfigError,
    SurveyConfig,
    normalize_label,
    parse_survey,
)
from pipeline_common.config.validate import validate_all

LOADER_LOCK = 724_001  # advisory lock key: two loaders never rebuild at the same time


def scale_key(survey_key: str, scale: str) -> str:
    return f"{survey_key}:{scale}"


def config_json(config: SurveyConfig) -> dict[str, Any]:
    """The validated config as plain JSON (what is stored and hashed)."""
    stored: dict[str, Any] = json.loads(config.model_dump_json(by_alias=True, exclude_none=True))
    return stored


def config_hash(config: SurveyConfig) -> str:
    canonical = json.dumps(config_json(config), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class DerivedRows:
    question_versions: list[dict[str, Any]] = field(default_factory=list)
    field_map: list[dict[str, Any]] = field(default_factory=list)
    scale_labels: list[dict[str, Any]] = field(default_factory=list)


def derive_rows(config: SurveyConfig) -> DerivedRows:
    rows = DerivedRows()
    key = config.survey_key

    for scale_name, scale in config.scales.items():
        seen: dict[str, int] = {}
        for value, accepted_labels in scale.labels.items():
            for accepted in accepted_labels:
                seen[normalize_label(accepted)] = value
        rows.scale_labels += [
            {"scale_key": scale_key(key, scale_name), "label": normalized, "value": value}
            for normalized, value in seen.items()
        ]

    for question in config.questions:
        eras = sorted(question.labels, key=lambda label: label.from_)
        for number, era in enumerate(eras, start=1):
            following = eras[number].from_ if number < len(eras) else question.effective_to
            rows.question_versions.append(
                {
                    "survey_key": key,
                    "question_key": question.key,
                    "version_no": number,
                    "effective_from": era.from_,
                    "effective_to": following,
                    "question_type": question.type,
                    "metric": METRIC[question.type],
                    "scale_key": scale_key(key, question.scale) if question.scale else None,
                    "attribute": question.attribute,
                    "position": question.position,
                    "is_conditional": question.conditional,
                    "label_en": era.texts.get("en"),
                    "label_fr": era.texts.get("fr"),
                    "comparability_group": question.comparability_group,
                }
            )
        for survey_id in config.source.survey_ids:
            for source_field in question.source_fields:
                rows.field_map.append(
                    _field_row(
                        key,
                        survey_id,
                        source_field.id,
                        question.key,
                        "answer",
                        source_field.from_,
                        source_field.until,
                    )
                )
    identity = set(config.respondent.identity_fields) if config.respondent else set()
    for canonical, source_field_id in config.hidden_fields.items():
        # an identity field is role 'pii': it is hashed by the gate and removed from staging
        role = "pii" if canonical in identity else "hidden"
        for survey_id in config.source.survey_ids:
            rows.field_map.append(
                _field_row(key, survey_id, source_field_id, canonical, role, None, None)
            )
    for pii_field in config.pii.fields if config.pii else []:
        # every pii field is role 'pii': the gate hashes, bands or drops it, and staging removes it
        for survey_id in config.source.survey_ids:
            rows.field_map.append(
                _field_row(
                    key, survey_id, pii_field.source_field, pii_field.canonical, "pii", None, None
                )
            )
    return rows


def _field_row(
    survey_key: str,
    survey_id: str,
    field_id: str,
    question_key: str,
    role: str,
    effective_from: date | None,
    effective_to: date | None,
) -> dict[str, Any]:
    return {
        "survey_key": survey_key,
        "source_survey_id": survey_id,
        "source_field_id": field_id,
        "question_key": question_key,
        "role": role,
        # a missing start means "always": Postgres' -infinity, so the key column is never null
        "effective_from": effective_from.isoformat() if effective_from else "-infinity",
        "effective_to": effective_to,
    }


@dataclass
class LoadReport:
    new_versions: list[str]
    unchanged: list[str]
    question_versions: int
    field_map_rows: int
    scale_labels: int


def previous_configs(conn: Connection) -> dict[str, SurveyConfig]:
    """The latest stored config of each survey (rules 6 and 8 compare against these)."""
    rows = conn.execute(
        text(
            """
            select distinct on (survey_key) survey_key, config
            from meta.survey_config_version
            order by survey_key, loaded_at desc, config_version_id desc
            """
        )
    ).all()
    previous: dict[str, SurveyConfig] = {}
    for survey_key, stored in rows:
        try:
            previous[survey_key] = parse_survey(stored, source=f"stored {survey_key}")
        except ConfigError:
            continue  # a stored config from an older spec cannot be compared; do not block the load
    return previous


def load_configs(
    engine: Engine, configs: dict[str, SurveyConfig], *, git_commit: str | None = None
) -> LoadReport:
    """Validate against the files and the stored history, then store and rebuild. All or nothing."""
    with engine.begin() as conn:
        conn.execute(text("select pg_advisory_xact_lock(:k)"), {"k": LOADER_LOCK})
        problems = validate_all(configs, previous_configs(conn))
        if problems:
            raise ConfigError(problems)

        new, unchanged = [], []
        for config in configs.values():
            if _store_version(conn, config, git_commit):
                new.append(config.survey_key)
            else:
                unchanged.append(config.survey_key)
        return _rebuild(conn, new, unchanged)


def _store_version(conn: Connection, config: SurveyConfig, git_commit: str | None) -> bool:
    """Insert a history row if this config is not already the latest. True if it was stored."""
    digest = config_hash(config)
    latest = conn.execute(
        text(
            "select config_sha256 from meta.survey_config_version where survey_key = :k "
            "order by loaded_at desc, config_version_id desc limit 1"
        ),
        {"k": config.survey_key},
    ).scalar()
    if latest == digest:
        return False
    conn.execute(
        text(
            """
            insert into meta.survey_config_version (survey_key, config_sha256, config, git_commit)
            values (:k, :h, cast(:c as jsonb), :g)
            on conflict (survey_key, config_sha256)
            do update set loaded_at = now(), git_commit = excluded.git_commit
            """
        ),
        {
            "k": config.survey_key,
            "h": digest,
            "c": json.dumps(config_json(config)),
            "g": git_commit,
        },
    )
    return True


def _rebuild(conn: Connection, new: list[str], unchanged: list[str]) -> LoadReport:
    latest = (
        conn.execute(
            text(
                """
            select distinct on (survey_key) config
            from meta.survey_config_version
            order by survey_key, loaded_at desc, config_version_id desc
            """
            )
        )
        .scalars()
        .all()
    )
    derived = DerivedRows()
    for stored in latest:
        rows = derive_rows(parse_survey(stored, source="stored config"))
        derived.question_versions += rows.question_versions
        derived.field_map += rows.field_map
        derived.scale_labels += rows.scale_labels

    for table in ("question_version", "field_map", "scale_label_map"):
        conn.execute(text(f"delete from meta.{table}"))  # noqa: S608 (fixed table names)
    if derived.question_versions:
        conn.execute(
            text(
                """
                insert into meta.question_version
                  (survey_key, question_key, version_no, effective_from, effective_to,
                   question_type, metric, scale_key, attribute, position, is_conditional,
                   label_en, label_fr, comparability_group)
                values (:survey_key, :question_key, :version_no, :effective_from, :effective_to,
                        :question_type, :metric, :scale_key, :attribute, :position, :is_conditional,
                        :label_en, :label_fr, :comparability_group)
                """
            ),
            derived.question_versions,
        )
    if derived.field_map:
        conn.execute(
            text(
                """
                insert into meta.field_map
                  (survey_key, source_survey_id, source_field_id, question_key, role,
                   effective_from, effective_to)
                values (:survey_key, :source_survey_id, :source_field_id, :question_key, :role,
                        cast(:effective_from as date), :effective_to)
                """
            ),
            derived.field_map,
        )
    if derived.scale_labels:
        conn.execute(
            text(
                "insert into meta.scale_label_map (scale_key, label_normalized, value) "
                "values (:scale_key, :label, :value)"
            ),
            derived.scale_labels,
        )
    return LoadReport(
        new_versions=new,
        unchanged=unchanged,
        question_versions=len(derived.question_versions),
        field_map_rows=len(derived.field_map),
        scale_labels=len(derived.scale_labels),
    )
