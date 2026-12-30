"""Validation rules for survey configs (brief section 5.3).

All eleven rules, plus the reference rules a loader needs (scale and `penalty_on` exist, unique positions).
"""

import itertools
from collections import defaultdict
from datetime import date

from pipeline_common.config.models import (
    SCALED_TYPES,
    Question,
    SurveyConfig,
    normalize_label,
)

# columns every wide mart (marts.mart_survey__<survey_key>) has; a question key cannot take one of them
RESERVED_QUESTION_KEYS = frozenset(
    {
        "response_key",
        "study_key",
        "product_code",
        "sample_source",
        "quota_cell",
        "region",
        "language",
        "submitted_date",
        "is_finished",
        "is_reportable",
        "quality_flags",
    }
)


def validate_all(
    configs: dict[str, SurveyConfig],
    previous: dict[str, SurveyConfig] | None = None,
) -> list[str]:
    """Every problem across all files, as readable lines. `configs` maps a file name to its config;
    `previous` maps survey_key to the config that was loaded before (rules 6 and 8)."""
    problems: list[str] = []
    problems += _unique_across_files(configs)
    for name, config in configs.items():
        problems += [f"{name}: {p}" for p in validate_one(config)]
        if previous and config.survey_key in previous:
            problems += [
                f"{name}: {p}" for p in _against_previous(config, previous[config.survey_key])
            ]
    return problems


def _unique_across_files(configs: dict[str, SurveyConfig]) -> list[str]:
    problems: list[str] = []
    keys: dict[str, str] = {}
    survey_ids: dict[str, tuple[str, str]] = {}
    for name, config in configs.items():
        if config.survey_key in keys:
            problems.append(
                f"{name}: survey_key {config.survey_key!r} is already used by "
                f"{keys[config.survey_key]} (rule 1)"
            )
        keys[config.survey_key] = name
        for survey_id in config.source.survey_ids:
            slot = survey_id  # unique across source systems too: meta.field_map is keyed on it
            if slot in survey_ids and survey_ids[slot][0] != config.survey_key:
                owner_key, owner_file = survey_ids[slot]
                problems.append(
                    f"{name}: source survey id {survey_id!r} already belongs to "
                    f"{owner_key} ({owner_file}) (rule 1)"
                )
            survey_ids[slot] = (config.survey_key, name)
    return problems


def validate_one(config: SurveyConfig) -> list[str]:
    problems: list[str] = []
    problems += _scales(config)
    problems += _questions(config)
    problems += _field_ids(config)
    problems += _regulated(config)
    problems += _identity(config)
    problems += _products(config)
    return problems


def _products(config: SurveyConfig) -> list[str]:
    """Rule 11: with more than one product, a response must say which one it rates. (Product codes are
    unique because a duplicated YAML key is refused by the loader.)"""
    if config.study is None or len(config.study.products) < 2:
        return []
    if "product_code" in config.hidden_fields:
        return []
    return [
        "study.products has more than one product: hidden_fields.product_code is needed (rule 11)"
    ]


def _identity(config: SurveyConfig) -> list[str]:
    """Rule 5: an identity field is a hidden field or a `pii.fields` entry with action hmac.
    Also: a canonical name is used once across hidden fields and pii fields."""
    problems: list[str] = []
    hashed = {f.canonical for f in config.pii.fields if f.action == "hmac"} if config.pii else set()
    if config.respondent is not None:
        unknown = [
            f
            for f in config.respondent.identity_fields
            if f not in config.hidden_fields and f not in hashed
        ]
        if unknown:
            problems.append(
                f"respondent.identity_fields {unknown} are neither hidden fields nor pii.fields "
                "with action hmac (rule 5)"
            )
    if config.pii:
        canonicals = [f.canonical for f in config.pii.fields]
        for name in sorted({c for c in canonicals if canonicals.count(c) > 1}):
            problems.append(f"pii.fields: canonical {name!r} appears twice (rule 5)")
        for name in sorted(set(canonicals) & set(config.hidden_fields)):
            problems.append(f"{name!r} is both a hidden field and a pii.fields canonical (rule 5)")
    return problems


def _regulated(config: SurveyConfig) -> list[str]:
    """Rule 9: a regulated survey has a complete screener pointing at real questions and options."""
    screener = config.screener
    if not config.regulated:
        return []
    if screener is None:
        return ["regulated: true needs a screener block (rule 9)"]
    problems: list[str] = []
    if config.reporting is not None and config.reporting.min_cell_size < 30:
        problems.append("regulated: true needs reporting.min_cell_size of at least 30 (rule 9)")

    def choice_question(field: str, role: str) -> Question | None:
        question = config.question(field)
        if question is None:
            problems.append(f"screener.{role} {field!r} is not a question key (rule 9)")
            return None
        if question.type != "single_choice":
            problems.append(f"screener.{role} {field!r} must be a single_choice question (rule 9)")
            return None
        return question

    consent = choice_question(screener.consent_field, "consent_field")
    age = choice_question(screener.age_field, "age_field")
    smoker = (
        choice_question(screener.smoker_field, "smoker_field") if screener.smoker_field else None
    )

    for question, role, values in (
        (consent, "consent_value", [screener.consent_value]),
        (age, "underage_values", screener.underage_values),
        (smoker, "qualifying_values", screener.qualifying_values),
    ):
        if question is None:
            continue
        unknown = [v for v in values if v not in (question.options or {})]
        if unknown:
            problems.append(
                f"screener.{role} {unknown} are not options of {question.key!r} (rule 9)"
            )
    if consent is not None and consent.position != 1:
        problems.append("the consent question must have position 1 (rule 9)")
    if age is not None and age.position != 2:
        problems.append("the age question must have position 2 (rule 9)")
    return problems


def _scales(config: SurveyConfig) -> list[str]:
    problems: list[str] = []
    for scale_key, scale in config.scales.items():
        seen: dict[str, int] = {}
        for value, labels in scale.labels.items():
            for label in labels:
                normalized = normalize_label(label)
                if normalized in seen and seen[normalized] != value:
                    problems.append(
                        f"scale {scale_key!r}: label {label!r} maps to both "
                        f"{seen[normalized]} and {value} (rule 2)"
                    )
                seen[normalized] = value
    return problems


def _questions(config: SurveyConfig) -> list[str]:
    problems: list[str] = []
    keys = [q.key for q in config.questions]
    for key in sorted({k for k in keys if keys.count(k) > 1}):
        problems.append(f"question key {key!r} appears more than once")
    positions = [q.position for q in config.questions]
    for position in sorted({p for p in positions if positions.count(p) > 1}):
        problems.append(f"position {position} is used by more than one question")

    for question in config.questions:
        where = f"question {question.key!r}"
        if question.key in RESERVED_QUESTION_KEYS:
            problems.append(f"{where}: this name is a column of the wide mart, choose another key")
        if question.type in SCALED_TYPES and question.type != "jar" and question.scale is None:
            problems.append(f"{where}: type {question.type} needs a scale (rule 2)")
        if question.scale is not None and question.scale not in config.scales:
            problems.append(f"{where}: scale {question.scale!r} is not defined in scales (rule 2)")
        problems += [f"{where}: {p}" for p in _source_field_ranges(question)]
        problems += [f"{where}: {p}" for p in _label_history(question, config.languages)]
        problems += [f"{where}: {p}" for p in _options(question)]
        if question.type == "jar":
            problems += [f"{where}: {p}" for p in _jar(question, config)]
        elif question.penalty_on is not None:
            problems.append(f"{where}: penalty_on is only for jar questions")
    return problems


def _source_field_ranges(question: Question) -> list[str]:
    """Rule 3: the date ranges of one question's source fields neither overlap nor leave a gap."""
    fields = sorted(
        question.source_fields, key=lambda f: (f.from_ is not None, f.from_ or date.min)
    )
    problems: list[str] = []
    for earlier, later in itertools.pairwise(fields):
        if earlier.until is None:
            problems.append(
                f"field {earlier.id!r} has no end date but {later.id!r} follows it (rule 3)"
            )
        elif later.from_ is None:
            problems.append(
                f"field {later.id!r} has no start date but follows {earlier.id!r} (rule 3)"
            )
        elif later.from_ < earlier.until:
            problems.append(f"fields {earlier.id!r} and {later.id!r} overlap (rule 3)")
        elif later.from_ > earlier.until:
            problems.append(f"gap between fields {earlier.id!r} and {later.id!r} (rule 3)")
    return problems


def _label_history(question: Question, languages: list[str]) -> list[str]:
    problems: list[str] = []
    dates = [label.from_ for label in question.labels]
    if any(a >= b for a, b in itertools.pairwise(dates)):
        problems.append("label 'from' dates must be strictly ascending (rule 7)")
    for label in question.labels:
        missing = [lang for lang in languages if lang not in label.texts]
        unknown = [lang for lang in label.texts if lang not in languages]
        if missing:
            problems.append(f"label from {label.from_} lacks language(s) {missing} (rule 7)")
        if unknown:
            problems.append(
                f"label from {label.from_} uses language(s) {unknown} not in languages (rule 7)"
            )
    return problems


def _options(question: Question) -> list[str]:
    if question.options is None:
        return []
    problems: list[str] = []
    seen: dict[str, str] = {}
    for option, labels in question.options.items():
        for label in labels:
            normalized = normalize_label(label)
            if normalized in seen and seen[normalized] != option:
                problems.append(
                    f"label {label!r} belongs to options {seen[normalized]!r} "
                    f"and {option!r} (rule 2)"
                )
            seen[normalized] = option
    return problems


def _jar(question: Question, config: SurveyConfig) -> list[str]:
    problems: list[str] = []
    if question.scale is not None and question.scale in config.scales:
        scale = config.scales[question.scale]
        if (scale.min, scale.max) != (1, 5):
            problems.append(
                f"a jar question needs a 1-5 scale, {question.scale!r} is "
                f"{scale.min}-{scale.max} (rule 10)"
            )
    if question.penalty_on is None:
        problems.append("a jar question must name a hedonic question in penalty_on (rule 10)")
    else:
        target = config.question(question.penalty_on)
        if target is None or target.type != "hedonic":
            problems.append(
                f"penalty_on {question.penalty_on!r} must be a hedonic question (rule 10)"
            )
    return problems


def _field_ids(config: SurveyConfig) -> list[str]:
    """Rule 4: one field id belongs to one question, pii field or hidden field, never two places."""
    owners: dict[str, set[str]] = defaultdict(set)
    for question in config.questions:
        for field in question.source_fields:
            owners[field.id].add(f"question {question.key!r}")
    for canonical, field_id in config.hidden_fields.items():
        owners[field_id].add(f"hidden field {canonical!r}")
    for pii_field in config.pii.fields if config.pii else []:
        owners[pii_field.source_field].add(f"pii field {pii_field.canonical!r}")
    return [
        f"field id {field_id!r} is used by {' and '.join(sorted(places))} (rule 4)"
        for field_id, places in sorted(owners.items())
        if len(places) > 1
    ]


def _against_previous(config: SurveyConfig, previous: SurveyConfig) -> list[str]:
    """Rules 6 and 8: a loaded question keeps its type and scale and is never silently dropped."""
    problems: list[str] = []
    for old in previous.questions:
        new = config.question(old.key)
        if new is None:
            problems.append(
                f"question {old.key!r} was removed; keep it with effective_to "
                f"instead of deleting it (rule 8)"
            )
            continue
        if new.type != old.type:
            problems.append(
                f"question {old.key!r}: type changed {old.type} -> {new.type}; "
                f"use a new key (rule 6)"
            )
        if new.scale != old.scale:
            problems.append(
                f"question {old.key!r}: scale changed {old.scale} -> {new.scale}; "
                f"use a new key (rule 6)"
            )
    return problems
