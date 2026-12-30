# receiver

FastAPI service that accepts signed webhooks and appends them, untouched, to `raw.response_event`.
It parses only the envelope (event name, survey id, response id) and does nothing else with the payload.

## Endpoints

| Route | Meaning |
| --- | --- |
| `POST /hooks/{instance}` | A webhook from a configured source instance, e.g. `formbricks_main` |
| `GET /healthz` | 200 when the database answers and every source secret file exists, else 503 |

## Answers

| Status | When | `meta.ingest_rejection.reason` |
| --- | --- | --- |
| 202 `accepted` | stored | |
| 202 `duplicate` | same `dedupe_key` already stored (a retry) | |
| 400 | signed but not a valid envelope | `malformed_envelope` |
| 401 | no signature headers, bad or old timestamp, wrong signature | `missing_signature_headers`, `bad_timestamp`, `stale_timestamp`, `bad_signature` |
| 404 | instance not configured (not recorded) | |
| 413 | body over 512 KB | `body_too_large` |
| 429 | more than 50 requests per second to one instance path | |
| 503 | database down, or the secret file missing/empty/malformed (fails closed) | |

A rejection row holds the time, path, reason, SHA-256 and size of the body, never the body itself.

## Checks, in order

rate limit, instance known, size cap (declared length first, then while streaming), secret readable,
signature over the **raw bytes** (Standard Webhooks, constant-time compare, any `v1,` entry may match),
timestamp within +-5 minutes, envelope, insert.

## Database access

Connects as `ingest_rw`, which can only INSERT. The insert is `INSERT ... ON CONFLICT DO NOTHING`
without a conflict target and without `RETURNING` (both would need SELECT); a row count of 0 means the
event was a duplicate. `dedupe_key = source_system:source_instance:webhook-id`.

## Configuration (environment)

`RECEIVER_SOURCES` (`formbricks_main=formbricks`), `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`,
`SECRETS_DIR`, `INGEST_RW_PASSWORD_FILE`, `MAX_BODY_BYTES`, `TIMESTAMP_TOLERANCE_SECONDS`,
`RATE_LIMIT_PER_SECOND`. Each instance's signing secret is the file `<instance>_webhook_secret` in
`SECRETS_DIR`. Secrets are files, never environment variables.

Rate limiting is per process; the container runs one worker.
