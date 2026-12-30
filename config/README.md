# Survey configs

One YAML file per survey in `config/surveys/`. The Pydantic model `SurveyConfig`
(`packages/pipeline_common/src/pipeline_common/config/models.py`) is the source of truth for the format;
[brief section 5](../docs/project-brief.md) explains every key.

```bash
make config-validate    # check every file (no database)
make load-config        # validate, then store versions and rebuild the meta tables
```

## What the loader does

`pipeline config load` validates all files together and against the config stored last time, then in one
transaction:

1. appends a row to `meta.survey_config_version` when a config's hash changed (an unchanged file adds
   nothing);
2. rebuilds `meta.question_version`, `meta.field_map` and `meta.scale_label_map` from the latest config of
   every survey. dbt reads those tables and never reads YAML.

Scale keys are stored as `<survey_key>:<scale>` so two surveys can use the same scale name.

## Format and checks

Every block has a model, and an unknown or duplicated key is an error. All validation rules 1 to 11 of the
[brief](../docs/project-brief.md) section 5.3 are enforced. `config/schema/survey.schema.json` (from
`make config-schema`) gives editors completion. Files starting with `_` are templates and are not loaded.
To add a survey, follow [onboarding-a-survey.md](../docs/onboarding-a-survey.md).

## Things that bite

- **Quote keys that look like numbers.** In YAML 1.1 an unquoted `18_24` is the integer 1824. Write
  `"18_24":`. The loader reports the exact place if you forget.
- **Quote `yes` and `no`** (they are booleans), and dates are `2026-01-01`.
- **Field ids are the source tool's ids.** For Formbricks that is the element id of the question; hidden
  fields are listed under `hidden_fields` as `canonical name: source field id`.
- **A renamed field** keeps its question key: list both ids under `source_fields` with `until` and `from`
  dates (a local date, in Europe/Paris), without gap or overlap.
- **Answer labels** are compared after NFKC normalisation, trimming and lower-casing, in every language
  you list. A label the scale does not know is excluded from `fact_answer` (`parse_status =
  unmapped_label`) until you add it.
- **Never change a question's `type` or `scale`**, and never delete a loaded question: add a new key, or
  keep the old one with `effective_to`.
