# 0003. Ingestion contract: append-only raw, deduplicated by the source's event identity

- Status: accepted
- Date: 2026-12-26 (records what has been built since P0 and P1)
- Deciders: project owner
- Related: [0008](0008-raw-mutability-limited-to-privacy-jobs.md), [0016](0016-common-envelope-and-pull-connectors.md)

## Decision

- Every event is one row of `raw.response_event`, inserted with `on conflict do nothing` on
  `dedupe_key = <system>:<instance>:<event id>`.
- Event id: the webhook id (Formbricks), the script's `eventId` (Google Forms), and a hash of the content for
  pulled and uploaded rows. A source without a stable id is refused rather than given a hash of the request
  body, which would merge two identical answers.
- The receiver verifies the signature and the timestamp, stores, and answers `202`. It does not interpret
  answers. It answers `503` when the database is down, so the sender retries.
- Later events of a response do not overwrite earlier ones; `int_response_latest` picks the newest.

## Confirmation

The receiver contract tests, `make e2e-idempotency`, `tests/e2e/test_replay.py`.
