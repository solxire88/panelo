# 0004. Incremental staging reads by screening time, with an overlap; one transform run at a time

- Status: accepted
- Date: 2026-12-26 (records what has been built since P1 and P2)
- Deciders: project owner

## Decision

- Staging models are incremental on `screened_at` (not submission time), so a late event is processed on the
  next run whatever its date. Each run re-reads an overlap before its cursor and replaces by key
  (`delete+insert`), so a transaction that committed late is not missed and nothing is duplicated.
- Everything after staging is rebuilt in full (cheap below a million responses).
- The 15-minute transform, the nightly build and erasure carry the tag `queue=transform`; Dagster runs one
  such run at a time (`infra/deploy/dagster/dagster.yaml`). Pulls have their own single-run queue.
- No model reads the clock, so a full rebuild gives identical tables (SC4, `make replay`).

## Confirmation

`tests/e2e/test_dbt_models.py`, `tests/e2e/test_replay.py`.
