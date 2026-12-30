# 0009. Google Forms push through Apps Script; files through the receiver

- Status: accepted
- Date: 2026-12-26
- Deciders: project owner
- Related: [0003](0003-ingestion-contract-and-dedupe.md), [0016](0016-common-envelope-and-pull-connectors.md)

## Context and problem statement

Google Forms has no webhook. Some studies arrive only as a CSV or Excel file.

## Considered options

1. Poll the Forms API only.
2. **An installable `onFormSubmit` Apps Script posts each submission to the receiver, signed; the Forms API
   is only the nightly reconciliation (chosen).**
3. For files: a command run on the server, or **an HTTP upload behind Caddy basic auth (chosen)**.

## Decision

- `integrations/google_forms/Code.gs` signs `HMAC-SHA256(secret, timestamp + "." + body)` and sends
  `responseId` and an `eventId` reused on retries. The receiver refuses a payload without them, so dedupe
  never falls back to a body hash.
- Answers are keyed by question title, the one name the script and the API share.
- `POST /upload/<instance>?survey_id=&filename=` takes `.csv` or `.xlsx` (never `.xlsm`), 20 MB, values
  only. One file is one batch; a row already stored is not stored again.

## Consequences

- A renamed Google Forms question is a renamed field: add a dated `source_fields` entry.
- The equality of the Apps Script response id and the API `responseId` has not been checked on a live form,
  so reconciliation also treats a response submitted within 2 seconds of a stored one as already held.
- Uploaded and pushed rows are screened by the gate like every other source.

## Confirmation

`apps/receiver/tests/test_google_and_upload.py`, `tests/e2e/test_file_upload.py`. No live Google account was
used.
