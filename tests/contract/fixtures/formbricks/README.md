# Formbricks webhook fixtures

Recorded from Formbricks **6.2.3** on 2026-11-29 with `scripts/formbricks-recorder/` (synthetic data
only). One file per delivery: `headers` and the exact raw `body` string as received, because the
signature covers the raw bytes.

| Folder | Respondent | Events |
| --- | --- | --- |
| `adult_smoker/` | Adult daily smoker, free-text comment with a fake phone number (for the P2 PII scan) | created, updated (partial), updated (finished), finished |
| `underage/` | Age band "Under 18" (for the age and consent gate, SC13) | same four |

`survey_definition.json` is the survey as Formbricks stores it (blocks, elements, choices, hidden
fields). `webhook_secret.txt` is the signing secret of the throwaway instance: **test-only**, it
exists so the contract tests can verify the recorded signatures. Do not use it anywhere else.

Not recorded, derived in the receiver tests (task 8): unsigned request, bad signature, stale
timestamp, oversized body.

## What the recording established

1. **Signature (Standard Webhooks).** Headers `webhook-id`, `webhook-timestamp`, `webhook-signature`.
   The signature is `v1,<base64>`; it is HMAC-SHA256 over `"{webhook-id}.{webhook-timestamp}.{raw body}"`
   with the base64-decoded part of the `whsec_` secret. All 8 recorded signatures verify; one changed
   byte fails. The header may hold several space-separated `v1,...` values, so accept any match.
2. **Answers are cumulative.** The recorder sent only the NEW answers at each step, yet every later
   webhook carries all earlier answers: Formbricks merges them server side. This confirms the
   assumption in brief section 3 (`int_response_latest` may keep the newest event per response).
3. **The last step fires two events.** Completing a response sends `responseUpdated` (finished true)
   and then `responseFinished`, with identical `data`. Store both; the latest wins.
4. **`webhook-id` is unique per delivery** (8 distinct ids for 8 events), so it is a usable
   `source_event_id` for `dedupe_key`. Whether a retry reuses the id could not be tested here.
5. **Body shape.** `{webhookId, event, data: {id, createdAt, updatedAt, surveyId, finished, data,
   meta, language, contact, contactAttributes, tags, dataByQuestionCode, survey, ...}}`. The response
   id is `data.id` and is the same for every event of one response.
6. **Answers are keyed by element id and hold the label text**, not a code: `"age_band": "35-44"`,
   `"overall_liking": "Like moderately"`. The adapter must map labels to scale values through
   `meta.scale_label_map`. `dataByQuestionCode` repeats them under `q1`..`q7` (auto codes; do not rely
   on them).
7. **Hidden fields are keys inside `data`** (`panelist_id`, `panel_source`, `sample_cell`), mixed with
   the answers. The adapter must separate them using the survey's `hiddenFields.fieldIds`.
8. **`meta`** carries only `userAgent.device` here; there is no IP address in the payload.
