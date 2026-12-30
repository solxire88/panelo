# Privacy

What the pipeline does with personal data. The assessment template is [dpia.md](dpia.md); this page is not
legal advice.

| Topic | Behaviour |
| --- | --- |
| Age and consent | Responses of under-18s or without consent are deleted from every layer before any transform; only a count per day, survey and reason remains. Unrecognised answer texts fail closed. |
| Identifiers | Hashed with a keyed HMAC before analysis; the key is a secret file. |
| Free text | Redacted (Presidio) before `core`; no comment is shown in any mart or dashboard. |
| Small groups | Every dashboard metric is hidden under 30 respondents. |
| Access | Separate Postgres roles; Superset reads `marts` only; the health app reads counts and statuses only. |
| Per-response tables | `marts.mart_survey__<key>` holds one row per response. Treat access to it as access to pseudonymized health data; give client users only the aggregated datasets. |
| Retention | Raw identity values and free text become tokens after `retention.raw_pii_days`. **`retention.response_days` (deleting old responses) is not implemented yet.** |
| Erasure | By panelist id; verified across layers; suppression stops a re-sent response; backups older than the request are covered by replaying the erasure ledger after a restore. |
| Backups | Encrypted only if `AGE_RECIPIENT` is set. Kept 35 days. |
| Third parties | No data leaves the server except alert messages (names and counts) and, if configured, the encrypted backup. |

Not done: the Superset role `client_viewer` that hides the per-response tables has to be created by hand; no
subject-access export.
