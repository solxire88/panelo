# 0016. One common envelope in raw, and pulls that screen before they re-read

- Status: accepted
- Date: 2026-12-26
- Deciders: project owner
- Related: [0008](0008-raw-mutability-limited-to-privacy-jobs.md), [0013](0013-regulated-research-gate.md)

## Context and problem statement

Four sources deliver answers in four shapes. The gate, retention, erasure and dbt must treat them alike.
LimeSurvey has no webhook, and webhooks of the other sources can fail silently. Re-reading a source must not
count a purged response twice (brief 3.8, step 6).

## Considered options

1. One staging model and one gate path per source.
2. **Every connector writes the Formbricks-shaped envelope into `raw.response_event.payload`; one staging
   model (`stg_events`) reads all of them (chosen).**

## Decision

- Envelope: `{event, data: {id, surveyId, finished, createdAt, updatedAt, language, meta, data: {field: answer}}}`.
  Metadata and tracking columns of a source (IP address, referrer, token) are dropped before raw.
- A pulled row's event id is a hash of its content, so an unchanged row is stored once.
- LimeSurvey is pulled every 5 minutes through a cursor per survey on response ids, one batch and
  transaction per 500 rows. The last `lookback_responses` ids are read again (a response can be completed
  after a later one). Re-read and reconciliation rows are screened in memory first: a response that would not
  pass is neither written nor counted.
- Connectors write as `ingest_rw` (it may now read `ingest_batch.batch_id`, nothing else) and read state as
  `transform_rw`.

## Consequences

- `raw` holds the normalized envelope, not the source's original row. What a source returned can be read
  again from the source.
- A response that started before the lookback window and was completed after it was passed is found by the
  nightly reconciliation, not by the pull.
- A failing response that only a re-read would find is never counted.

## Confirmation

`tests/e2e/test_limesurvey_pull.py` (fake RemoteControl server). Not checked against a live server.
