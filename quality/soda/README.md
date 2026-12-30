# Soda contracts

Boundary checks on the `core` tables, run by the `soda_contracts` asset after the dbt models in every
`transform_15min` run (Soda Core 4, `soda-postgres`). One file per table under `contracts/`:

| Contract | What it guards |
| --- | --- |
| `fact_response.yml` | every column declared with its type (the schema check), keys present and unique, `respondent_key` is 64 hex characters, counts and durations not negative |
| `fact_answer.yml` | declared columns, keys, only `mapped` or `text` answers, no free-text rows |
| `fact_answer_text.yml` | declared columns, keys, redacted text present and holding no email address |

`dataset:` names the database through the `database` variable (default `warehouse`); the asset passes the
real one. Connection values come from `SODA_PG_*` environment variables that the asset sets from the
`Warehouse` resource; no secret is in these files.

Results go to `meta.quality_check_result` (`tool = 'soda'`), next to the dbt test results (`tool = 'dbt'`).
A failing Soda check is logged and shown in the asset's metadata; it does not fail the run, because the data
is already built. A table that does not exist yet (before its model first runs) is `skipped`.

Soda sends anonymous usage data to its own collector by default. This project sets
`SODA_CORE_TELEMETRY_ENABLED=false` in the Dagster image and in `quality_results.py`.
