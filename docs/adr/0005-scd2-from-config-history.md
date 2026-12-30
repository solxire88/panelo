# 0005. SCD2 `dim_question` from config history, no dbt snapshots

- Status: accepted
- Date: 2026-12-26
- Deciders: project owner
- Related: [0002](0002-single-postgres-schemas-and-roles.md), brief C5 and section 3.7

## Context and problem statement

Questions are renamed and reworded mid-field. Each answer has to join the wording that was valid when the
response was submitted, and a full rebuild from raw must give identical rows.

## Considered options

1. **Re-flatten `meta.question_version` from the latest config of each survey (chosen).**
2. dbt snapshots.

## Decision

The YAML carries the whole dated history (`source_fields` ranges, `labels[]`, `effective_to`).
`pipeline config load` appends every distinct config to `meta.survey_config_version` and rebuilds
`meta.question_version`; `core.dim_question` is a plain model over it with half-open validity ranges.
`fact_answer` joins the version valid on the local `submitted_date`. A date before the first version
(rule R021) takes the first one, and a date after a removal takes the last one, so the key is never null.

## Consequences

- Rebuildable: no state lives only in a dbt table, so replay gives the same keys (`md5(survey|question|version)`).
- History is only as good as the config: deleting a label entry rewrites the past. Validation rules 6 and 8
  stop type changes and question removal; label history edits are visible in `meta.survey_config_version`.

## Confirmation

`tests/e2e/test_question_versions.py` (rename scenario, SC8) and the dbt test `question_versions_do_not_overlap`.
