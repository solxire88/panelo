# 0015. Per-survey wide marts are built by a post-hook, not one model per survey

- Status: accepted
- Date: 2026-12-26
- Deciders: project owner

## Context and problem statement

Analysts want one wide table per survey (`marts.mart_survey__<survey_key>`, brief 3.6), and a new survey
must need no new SQL (goal G5). dbt needs one file per model and cannot create models from data.

## Considered options

1. **One index model (`mart_survey_index`) whose post-hook builds every survey's table with the
   `pivot_survey` macro (chosen).**
2. A generator that writes one model file per config and commits it.

## Decision

Option 1. Columns come from `meta.question_version`; names are question keys (validated slugs, and the
fixed columns are reserved names). Free text is never a column.

## Consequences

- Onboarding needs no SQL. The tables are not dbt models, so they have no dbt docs, tests or lineage;
  `tests/e2e/test_wide_marts.py` covers them.
- They hold one row per response, so erasure deletes from them (grant in migration 0011) and the PII scan
  covers them. In Superset they belong to the analyst role only; no dataset is shipped for them.
