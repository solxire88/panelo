"""`SurveyConfig`: one YAML file per survey (brief section 5).

Every documented block has a model; an unknown key anywhere, a duplicated YAML key or a wrong type is an
error, so a typo cannot pass silently. `survey.schema.json` is generated from these models.
"""

import re
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SPEC_VERSION = 1
SLUG = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
QUESTION_KEY = re.compile(r"^[a-z][a-z0-9_]{1,60}$")

QuestionType = Literal[
    "hedonic",
    "purchase_intent",
    "jar",
    "likert",
    "single_choice",
    "multi_choice",
    "free_text",
    "numeric",
    "boolean",
    "nps",
    "csat",
    "ces",
]
SCALED_TYPES = frozenset({"hedonic", "purchase_intent", "jar", "likert", "nps", "csat", "ces"})
# What each question type measures, used by dashboards; not an arbitrary label.
METRIC = {
    "hedonic": "liking",
    "purchase_intent": "purchase_intent",
    "jar": "jar",
    "likert": "likert",
    "nps": "nps",
    "csat": "csat",
    "ces": "ces",
    "numeric": "numeric",
    "boolean": "boolean",
    "single_choice": "choice",
    "multi_choice": "choice",
    "free_text": "text",
}
KNOWN_HIDDEN = ("panelist_id", "sample_source", "product_code", "quota_cell", "honeypot")


def normalize_label(text: str) -> str:
    """The comparison form of an answer label: Unicode NFKC, trimmed, lower case (rule 2).

    Postgres computes the same with lower(btrim(normalize(x, NFKC))), so dbt matches on it.
    """
    return unicodedata.normalize("NFKC", text).strip().lower()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(_Strict):
    system: Literal["formbricks", "limesurvey", "google_forms", "file"]
    instance: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    survey_ids: list[str] = Field(min_length=1)
    ingest: Literal["webhook", "pull", "upload"]
    reconcile: Literal["none", "daily"] = "daily"
    freshness_target_minutes: int | None = Field(default=None, gt=0)


class Scale(_Strict):
    min: int
    max: int
    labels: dict[int, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _within_range(self) -> Self:
        if self.min >= self.max:
            raise ValueError("scale min must be below max")
        outside = [v for v in self.labels if not self.min <= v <= self.max]
        if outside:
            raise ValueError(f"label values {outside} are outside {self.min}..{self.max}")
        return self


class SourceField(_Strict):
    """A source field id that carries a question, valid from `from` (inclusive) until `until`
    (exclusive). Open ends mean always."""

    id: str = Field(min_length=1)
    from_: date | None = Field(default=None, alias="from")
    until: date | None = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.from_ and self.until and self.from_ >= self.until:
            raise ValueError(f"source field {self.id!r}: from must be before until")
        return self


class Label(_Strict):
    """Question wording from `from_` on; one text per language."""

    from_: date = Field(alias="from")
    texts: dict[str, str]

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _collect_languages(cls, data: Any) -> Any:
        if isinstance(data, dict) and "texts" not in data:
            rest = {k: v for k, v in data.items() if k != "from"}
            return {"from": data.get("from"), "texts": rest}
        return data


class Question(_Strict):
    key: str
    type: QuestionType
    scale: str | None = None
    position: int = Field(ge=1)
    conditional: bool = False
    source_fields: list[SourceField] = Field(min_length=1)
    labels: list[Label] = Field(min_length=1)
    options: dict[str, list[str]] | None = None
    attribute: str | None = None
    penalty_on: str | None = None
    comparability_group: str | None = None
    effective_to: date | None = None

    @field_validator("key")
    @classmethod
    def _key_is_a_slug(cls, value: str) -> str:
        if not QUESTION_KEY.match(value):
            raise ValueError("question key must be a lowercase slug (a-z, 0-9, _)")
        return value

    @field_validator("source_fields", mode="before")
    @classmethod
    def _allow_bare_ids(cls, value: Any) -> Any:
        return (
            [{"id": v} if isinstance(v, str) else v for v in value]
            if isinstance(value, list)
            else value
        )


class Screener(_Strict):
    """The questions that decide whether a response may be analysed at all (brief section 3.8).

    Fields name QUESTIONS (by key), values name OPTIONS of those questions (by option key); the
    age and consent gate maps the answer text back to an option key before it compares.
    """

    consent_field: str
    consent_value: str
    age_field: str
    underage_values: list[str] = Field(min_length=1)
    smoker_field: str | None = None
    qualifying_values: list[str] = Field(default_factory=list)


class Respondent(_Strict):
    """Which hidden fields identify a respondent. They are hashed (HMAC), never analysed."""

    identity_fields: list[str] = Field(default_factory=list)


class PiiField(_Strict):
    """A source field that holds personal data and what happens to it (brief section 5.1)."""

    source_field: str
    canonical: str
    action: Literal["hmac", "drop", "band"]
    normalize: Literal["email", "phone_e164", "trim_lower", "none"] = "none"
    band: Literal["age_10y", "region_fr_be"] | None = None

    @model_validator(mode="after")
    def _band_only_for_band(self) -> "PiiField":
        if self.action == "band" and self.band is None:
            raise ValueError("action band needs a band: age_10y or region_fr_be")
        if self.action != "band" and self.band is not None:
            raise ValueError("band is only for action band")
        return self


class Pii(_Strict):
    """hmac: hashed into the respondent key; drop: never read; band: replaced by a coarse band.
    Every one is removed from staging."""

    scan_free_text: bool = True
    fields: list[PiiField] = Field(default_factory=list)

    def field(self, canonical: str) -> PiiField | None:
        return next((f for f in self.fields if f.canonical == canonical), None)


class Product(_Strict):
    brand: str
    variant: str
    benchmark: bool = False


class Study(_Strict):
    """The study a survey belongs to (brief section 5.1); `products` maps the blind code to the product."""

    study_key: str
    client: str | None = None
    category: str | None = None
    methodology: Literal["monadic"] | None = None
    field_start: date | None = None
    field_end: date | None = None
    target_completes: int | None = Field(default=None, gt=0)
    products: dict[str, Product] = Field(default_factory=dict)
    sample_sources: list[str] = Field(default_factory=list)
    quotas: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _field_dates(self) -> Self:
        if self.field_start and self.field_end and self.field_start > self.field_end:
            raise ValueError("field_start is after field_end")
        return self


QualityFlag = Literal[
    "bot_honeypot",
    "bot_speed",
    "speeder",
    "straightliner",
    "duplicate_superseded",
    "duplicate_payload",
    "partial",
]


class Speeder(_Strict):
    median_ratio: float | None = Field(default=None, gt=0, lt=1)
    min_sample: int | None = Field(default=None, ge=1)
    fallback_seconds: float | None = Field(default=None, gt=0)


class BotSpeed(_Strict):
    max_seconds: float | None = Field(default=None, gt=0)
    min_answers: int | None = Field(default=None, ge=1)


class Straightline(_Strict):
    min_items: int | None = Field(default=None, ge=2)


class Quality(_Strict):
    """Overrides of the flag thresholds; anything absent keeps the default in int_quality_signals."""

    speeder: Speeder | None = None
    bot_speed: BotSpeed | None = None
    straightline: Straightline | None = None
    duplicate_payload_window_minutes: int | None = Field(default=None, ge=1)
    duplicate_payload_min_answers: int | None = Field(default=None, ge=1)
    excluded_flags: list[QualityFlag] | None = None


class Reporting(_Strict):
    min_cell_size: int = Field(default=30, ge=1)  # a regulated survey needs at least 30 (rule 9)


class Nlp(_Strict):
    themes: str | None = None
    counts_only_themes: list[str] = Field(default_factory=list)


class Retention(_Strict):
    raw_pii_days: int = Field(default=30, ge=0)
    response_days: int = Field(default=730, ge=1)


class SurveyConfig(_Strict):
    spec_version: int
    survey_key: str
    display_name: str
    owner: str
    status: Literal["active", "paused", "retired"]
    regulated: bool = False
    source: Source
    languages: list[str] = Field(min_length=1)
    hidden_fields: dict[str, str] = Field(default_factory=dict)
    scales: dict[str, Scale] = Field(default_factory=dict)
    questions: list[Question] = Field(min_length=1)

    study: Study | None = None
    screener: Screener | None = None
    respondent: Respondent | None = None
    pii: Pii | None = None
    quality: Quality | None = None
    reporting: Reporting | None = None
    nlp: Nlp | None = None
    retention: Retention | None = None

    @field_validator("spec_version")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value != SPEC_VERSION:
            raise ValueError(
                f"unknown spec_version {value}; this loader reads version {SPEC_VERSION}"
            )
        return value

    @field_validator("survey_key")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not SLUG.match(value):
            raise ValueError(r"survey_key must match ^[a-z][a-z0-9_]{2,40}$")
        return value

    def question(self, key: str) -> Question | None:
        return next((q for q in self.questions if q.key == key), None)

    def scale_key_of(self, question: Question) -> str | None:
        """The scale a question uses: the named one, or None (implied scales come with P2)."""
        return question.scale


class ConfigError(Exception):
    """A config file cannot be used; the message lists every problem found."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def parse_survey(raw: dict[str, Any], *, source: str = "<config>") -> SurveyConfig:
    try:
        return SurveyConfig.model_validate(raw)
    except ValidationError as error:
        problems = [
            f"{source}: {'.'.join(str(p) for p in item['loc']) or '<root>'}: {item['msg']}"
            for item in error.errors()
        ]
        raise ConfigError(problems) from None


class _UniqueKeyLoader(yaml.SafeLoader):
    """PyYAML keeps the last of two equal keys without a word: a product or question would silently vanish."""


def _unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"key {key!r} appears twice", key_node.start_mark
            )
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def load_survey_file(path: Path) -> SurveyConfig:
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506 (a SafeLoader)
    except yaml.YAMLError as error:
        raise ConfigError([f"{path}: not valid YAML: {error}"]) from None
    if not isinstance(raw, dict):
        raise ConfigError([f"{path}: the file must hold a mapping at the top level"])
    return parse_survey(raw, source=str(path))
