"""`config/sources/<instance>.yml`: the non-secret settings of one source instance (brief section 4.1).

Secrets are never here: a setting names the secret FILE (in /run/secrets or secrets/), not its value.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from pipeline_common.config.models import ConfigError


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    system: Literal["formbricks", "limesurvey", "google_forms", "file"]
    base_url: str | None = None
    username: str | None = None
    password_secret: str | None = None  # LimeSurvey: the API user's password
    api_key_secret: str | None = None  # Formbricks management API
    service_account_secret: str | None = None  # Google: the service account JSON
    timezone: str = "Europe/Paris"  # the timezone of the source's own date strings
    lookback_responses: int = Field(default=200, ge=0)  # LimeSurvey: re-read this many ids
    # columns of the source export that are never stored (tracking data and the source's own metadata)
    drop_columns: list[str] = Field(
        default_factory=lambda: ["id", "token", "ipaddr", "refurl", "seed", "lastpage"]
    )
    # answer texts that mean "no answer"
    null_values: list[str] = Field(default_factory=lambda: ["", "N/A", "No answer", "Sans réponse"])
    # file uploads: which columns carry the response id, the submission time and the language
    columns: dict[Literal["response_id", "submitted_at", "language"], str] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def _needs(self) -> "SourceConfig":
        required = {
            "limesurvey": ("base_url", "username", "password_secret"),
            "google_forms": ("service_account_secret",),
        }.get(self.system, ())
        missing = [name for name in required if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{self.system} needs {', '.join(missing)}")
        return self


def load_sources(directory: Path) -> dict[str, SourceConfig]:
    """instance -> config, from every *.yml of the directory (none is fine: nothing to pull)."""
    sources: dict[str, SourceConfig] = {}
    problems: list[str] = []
    for path in sorted(directory.glob("*.yml")) if directory.is_dir() else []:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            source = SourceConfig.model_validate(raw)
        except (yaml.YAMLError, ValidationError) as error:
            problems.append(f"{path}: {error}")
            continue
        if path.stem != source.instance:
            problems.append(f"{path}: instance {source.instance!r} must match the file name")
        sources[source.instance] = source
    if problems:
        raise ConfigError(problems)
    return sources
