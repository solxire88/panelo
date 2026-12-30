# transform (dbt)

Turns raw webhook events into analysis tables. Runs as the `transform_rw` role: it reads `raw`, owns
`staging`, `intermediate`, `core` and `marts`, and cannot change `raw`, `privacy`, `meta` or `audit`.

```text
raw.response_event
  -> staging.stg_events     1 raw event: envelope parsed, answers kept as jsonb   (incremental)
  -> staging.stg_answers_long           1 event x field: every key of the answers object      (incremental)
  -> intermediate.int_response_latest   1 response: its newest event                          (table)
  -> intermediate.int_answers_mapped    1 event x field: question key, role, numeric value     (table)
  -> core.fact_answer                   1 response x answered question, latest version only   (table)
  -> core.fact_response                 1 response: study, product, sample source, quota cell (table)
  -> core.dim_survey / dim_product      from the latest loaded config                          (tables)
  -> marts.mart_product_scores          study x product x sample source x quota cell: counts, sums (table)
```

- **Incremental with overlap.** The two staging models read raw events newer than the newest one already
  loaded minus 15 minutes, and use `delete+insert` on a key, so re-reading is harmless (brief C10).
- **Newest event wins.** `int_response_latest` ranks a response's events by source time, then arrival
  time, then id, so a late-arriving older event never replaces a newer one. Formbricks answers are
  cumulative (recorded in task 6), so the newest event already holds every answer.
- **The config decides what a field means.** `int_answers_mapped` joins every field to
  `meta.field_map` (dated, in the deployment timezone, so a renamed field maps to the same question)
  and scaled answers to `meta.scale_label_map` for their numeric value. Hidden fields, fields outside
  the config, blank answers and labels the scale does not know get a `parse_status` and never reach
  `fact_answer`. It is a table rebuilt on every run, so a config change re-maps old events too.
- **Marts hold counts and sums only** (`mart_product_scores`: n, sum, sum of squares, top-2-box counts and
  one count per liking score), so any grain can be recomputed correctly. Small-cell suppression is applied
  in the Superset metrics, not in dbt, so totals stay right. The identity of respondents never reaches
  `fact_response` or a mart.
- **Free text is not a fact.** `fact_answer` excludes free-text answers: a comment can hold a phone number, an
  email or an IBAN, and nothing in core or the marts may (SC9, `tests/e2e/test_pii_scan.py`). The gate redacts
  each comment with Presidio (French and English) when its response passes; `fact_answer_text` holds only that
  redacted text, and an answer whose redaction is not written yet has no row.
- **Personal fields arrive banded.** A `pii.fields` entry with action `band` (a postcode) is removed from staging;
  the gate writes its band to `privacy.event_band` and `int_response_design` joins it, so `core.fact_response.region`
  is a region and the precise value exists only in raw until retention replaces it.
- **Quarantine is model logic.** `int_rule_evaluations` evaluates rules on each response's latest version:
  response-level blocks (unknown survey, a submission more than 10 minutes ahead of its arrival, a product not in
  the study) hold the response out of core and the marts; an unmapped label excludes only that answer; an unmapped
  field warns. `quarantine.rejected_records` lists them (derived: fixing the source clears it), and
  `int_event_outcome` gives every screened raw event exactly one outcome (accepted, superseded, quarantined),
  checked by the test `raw_events_fully_accounted` (SC6).
- **Quality flags.** `int_quality_signals` flags bots (a filled honeypot, or done in under 5 s), speeders (under
  0.33 x the survey's 30-day median duration; a 20 s floor below 50 finished responses), straightliners (4 or more
  answers with the same value on one scale), repeat completes by the same respondent, copied answer sets within
  10 minutes (only for 8 or more answers: a short questionnaire repeats by chance) and partials. The thresholds
  are the `quality:` block of the survey config. `fact_response` carries `quality_flags` and `is_reportable`
  (false when a flag in `quality.excluded_flags` applies); the marts count reportable responses only, and a
  flagged response keeps its answers in `fact_answer`. SC5 measures this against the generator's truth
  (`tests/e2e/test_quality_flags.py`). The truth applies the same rules to the generated data, so the test shows the
  SQL implements the rules, not that the thresholds suit real respondents: tune them on real data.
- **Not here yet:** option keys for choice questions, redaction of free text.

Schema names are used as written (`macros/generate_schema_name.sql`), not as dbt's default
`<target>_<custom>`. Tests: primary-key and relationship tests in the `_models.yml` files, plus
`tests/e2e/test_dbt_models.py`, which checks the models against the generator's ground truth.

## In Dagster

The same models run as Dagster assets (`apps/orchestration`), keyed like their tables
(`staging/stg_events`, `core/fact_answer`, source tables such as `raw/response_event`).
The job `transform_15min` runs `dbt build` through `dagster-dbt` and then records the run in
`meta.pipeline_run`. It carries the tag `queue: transform`, and the Dagster run queue allows one run with
that tag at a time. A sensor starts it (below); the image holds the dbt project and its manifest.

## Upgrading across the gate

The staging tables gained `screened_at` and lost the identity field when the age and consent gate and
pseudonymization arrived (migrations 0004 and 0005). A database that predates them keeps old staging rows, so
once, after the first transform run that includes the gate, rebuild the dbt layers:

```bash
make dbt ARGS="build --full-refresh"
```

Do the same after changing which fields are identity fields (`respondent.identity_fields`). A fresh database
needs nothing.

## Run it

```bash
make dbt                                   # with the stack up: dbt build as transform_rw
make dbt ARGS="run --select fact_answer"
```

Connection settings are `DBT_*` environment variables (see `profiles.yml`): `DBT_HOST`, `DBT_PORT`,
`DBT_DBNAME`, `DBT_USER`, `DBT_PASSWORD`, optional `DBT_ROLE`. No value is stored in the repository.
