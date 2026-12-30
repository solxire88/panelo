# privacy

Jobs that run as the `privacy_admin` role, the only role allowed to delete raw events or set
`screen_state`.

## `screen_and_pseudonymize`

One step, two jobs, in one transaction: decide who may be analysed (below), and give every passed event a
keyed pseudonym (see [Pseudonymization](#pseudonymization)).

## The age and consent gate

Every transform run starts here, before dbt reads anything (brief section 3.8):

- **Pass.** Consent is the consent option and the age answer is an adult band: every event of the
  response becomes `passed`. dbt reads only `passed` and `not_regulated` events.
- **Fail.** Consent answered and refused (`no_consent`, wins), or age answered and under 18 (`underage`):
  every raw event of the response is deleted, and so is anything it already left in the dbt staging
  tables. `meta.purged_response_count` grows by one per response (only when the opening event is among
  the deleted ones) and one `audit.privacy_action` row records counts, never content.
- **Pending.** Not both questions answered: nothing downstream sees it. After 24 hours it is deleted as
  `screener_incomplete`. A response of a survey no config knows is deleted after 7 days (survey `unknown`).
- **Not regulated.** Surveys with `regulated: false` become `not_regulated` at once.

Fail-closed on unknown text: an unrecognised consent answer is not consent (`no_consent`); an unrecognised
age answer cannot prove adulthood, so the response stays pending and expires.

The decision is the pure function in `decision.py`; `gate.py` reads the config and the events, applies the
verdicts and writes the counts in one transaction. Cumulative answers (task 6) mean the newest event of a
response carries everything, so the newest event decides for all of the response's events.

## Pseudonymization

In the same transaction that marks an event `passed`, the gate writes its **respondent key** to
`privacy.event_respondent`: `HMAC-SHA256(key, "respondent:" + normalized panelist id)` (`pseudonym.py`,
[ADR 0007](../../docs/adr/0007-pseudonymization-in-python-with-hmac.md)).

- The key is `secrets/hmac_key_v1` (64 hex characters), read from a file. The registry stores its version and an
  8-character fingerprint, never the key; a key that does not match the record is refused.
- Identity fields (config `respondent.identity_fields`) are removed from the answers in dbt staging, so the identifier
  never reaches `staging`, `intermediate`, `core` or `marts`. `core.dim_respondent` and `core.fact_response`
  carry the hash only.
- **Fail closed:** without the key the gate passes nothing, but it still deletes minors and refusals.
- Deleting a raw event deletes its respondent key (`ON DELETE CASCADE`).

Not here yet: banding of other personal fields, key rotation, the suppression list (with the erasure job).

## Erasure (art. 17, delete mode)

`privacy-admin erase` files a request for a panelist id read from **stdin** (never an argument: it would sit in
the shell history). Only the id's HMAC is stored. The Dagster job `erasure` (a sensor starts it) then, per request,
in one transaction under the same lock as the gate:

1. finds the person's responses by respondent key, and also the events still waiting to be screened, by hashing the
   identity in their payload;
2. deletes them from raw and from every dbt layer they reached, and their pseudonyms;
3. adds the person to `privacy.suppression`, so a webhook re-sent for them is deleted by the gate and never analysed;
4. verifies that nothing is left (zero rows in every table) and rolls everything back if anything is;
5. records the outcome (`completed`, or `no_match`, which still suppresses) and a counts-only audit row.

The marts are aggregates with no key, so they are rebuilt by the next transform run; the request is **second-verified**
(`verified_at`) only after a transform ran since and the marts agree with the facts again. The legal due date is 30
days after the request; the alert for an overdue request (7 days) comes with the P5 alerting.

The erasure job carries the tag `queue: transform`, so Dagster never runs it at the same time as a transform.
Manual dbt runs are outside that queue: do not run dbt by hand while an erasure is in progress.

## Free-text redaction

`privacy.redact.Redactor` removes names, emails, phone numbers (FR, BE and international), IBANs, cards and order
numbers from comments with Presidio and two spaCy models (`en_core_web_sm`, `fr_core_news_sm`). The language is
guessed from common function words so a name model never runs on the other language; on a tie both run. The gate
calls it for every free-text answer of a response that passes and writes the result to `privacy.text_redaction`
(keyed by the answer's source ids and the md5 of the text); dbt builds `core.fact_answer_text` from that table, so
the original text never reaches `core`. Erasure deletes the rows. The test set (`tests/support/redaction_set.py`)
holds 100 labelled comments; recall must stay at or above 0.90.

## Retention tokenization

`privacy.retention.tokenize_old_events` runs nightly (02:30 Europe/Paris, the `retention` job, same
`queue=transform` tag as the transform and the erasure). For every screened event older than the survey's
`retention.raw_pii_days` (default 30):

- each identity hidden field (`respondent.identity_fields`) becomes `hmac:v<version>:<respondent key>`, so a
  tokenized event still links to the same respondent;
- each free-text answer becomes its redacted text, in raw and in the two staging tables that copy it;
- the row gets `pii_state = 'tokenized'` and `pii_tokenized_at`; `payload_sha256` still holds the hash of the
  payload as received;
- one `retention_tokenize` row goes to `audit.privacy_action` with counts only.

Before it tokenizes, the same nightly job redacts any free text that passed the gate before redaction existed (or whose row was lost): `redact_missing`, up to 5,000 answers per night. Pending events are never touched. A second run changes nothing. Not covered yet: other payload fields that could
hold personal data (the user agent string, a contact object); the demo survey has none.

## Banding and hashed fields (`pii.fields`)

A survey config lists its personal fields under `pii.fields`; each has an `action`:

| Action | What the gate does | After `raw_pii_days` (retention) |
| --- | --- | --- |
| `band` | writes the coarse band to `privacy.event_band` (`age_10y`: `30-39`; `region_fr_be`: `FR-IDF`, `BE-BRU`); a value it cannot read becomes `unknown` | raw value replaced by the band |
| `hmac` | hashes it into the respondent key (when also an `identity_fields` entry) | raw value replaced by `hmac:v1:<key>` |
| `drop` | never read | removed from the payload |

All of them are removed from staging (role `pii` in `meta.field_map`), so dbt sees only the band: `core.fact_response.region`
comes from the `region_fr_be` band. A field id belongs to one of `questions`, `pii.fields` and `hidden_fields` (rule 4).

Not done: an `age_10y` column in core (no exact age is collected in the demo), key rotation (a runbook item, brief section 8:
add `hmac_key_v2`, re-hash from raw where plaintext still exists, map older tokens in `privacy.key_migration`).
