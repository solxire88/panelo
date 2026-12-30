"""`config/schema/survey.schema.json`, generated from `SurveyConfig` for editor autocomplete.

Two blocks have a YAML shorthand that pydantic accepts through a "before" validator; the schema describes
what people write, not the parsed shape.
"""

import json
from typing import Any

from pipeline_common.config.models import SurveyConfig

HEADER = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Survey configuration (spec_version 1)",
}


def survey_schema() -> dict[str, Any]:
    schema = SurveyConfig.model_json_schema(by_alias=True)
    definitions = schema["$defs"]
    # labels: [{from: 2026-01-01, en: "...", fr: "..."}]
    definitions["Label"] = {
        "type": "object",
        "description": "Question wording from a date on: `from` plus one text per language.",
        "properties": {"from": {"type": "string", "format": "date"}},
        "required": ["from"],
        "additionalProperties": {"type": "string"},
    }
    # source_fields: [attr_taste] is short for [{id: attr_taste}]
    field = definitions["Question"]["properties"]["source_fields"]
    field["items"] = {"anyOf": [{"type": "string"}, field["items"]]}
    return {**HEADER, **schema}


def rendered() -> str:
    return json.dumps(survey_schema(), indent=2, sort_keys=True) + "\n"
