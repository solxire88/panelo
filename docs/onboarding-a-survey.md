# Onboarding a survey

A new survey needs one YAML file, and for a pulled source a second small file and a secret. No code.

## Steps

1. Copy [`config/surveys/_template.yml`](../config/surveys/_template.yml) to
   `config/surveys/<survey_key>.yml`, fill it in and run `make config-validate`.
2. Connect the source:

   | Source | What to do |
   | --- | --- |
   | Formbricks | Create a webhook to `https://<HOOKS_HOST>/hooks/<instance>` (events `responseCreated`, `responseUpdated`, `responseFinished`) and put the signing secret Formbricks shows in `secrets/<instance>_webhook_secret`. |
   | LimeSurvey | Copy [`config/sources/examples/limesurvey_main.yml`](../config/sources/examples/limesurvey_main.yml) to `config/sources/<instance>.yml`; put the password of a read-only API user in `secrets/sources/<password_secret>` (`chmod 644`). Turn on "Date stamp" and RemoteControl (JSON-RPC). Pulled every 5 minutes. |
   | Google Forms | Paste [`integrations/google_forms/Code.gs`](../integrations/google_forms/Code.gs) into the form's Apps Script, set the `ENDPOINT` and `SHARED_SECRET` script properties, run `installTrigger` once. Question titles are the field ids. |
   | CSV / Excel | `curl -u admin --data-binary @file.csv -H 'content-type: text/csv' 'https://<HOOKS_HOST>/upload/file_main?survey_id=<id>&filename=file.csv'`. The file needs a `response_id` and a `submitted_at` column (other names: `columns:` in `config/sources/file_main.yml`). |

   A new instance name for Formbricks, Google Forms or files is also an entry in `RECEIVER_SOURCES` (and, for a
   webhook secret, in the `secrets:` lists) in `docker-compose.yml`. The instances `formbricks_main`,
   `google_forms_main`, `file_main` and any LimeSurvey instance need no compose change.
3. Run `make up` (rebuilds and loads the config) or, with the stack running, `make load-config`.
4. Submit a test response. After the next transform run (about 5 minutes):
   - `make drift` lists no unmapped field for the survey;
   - `select * from quarantine.rejected_records where survey_key = '<key>'` is empty;
   - the response is in `marts.mart_survey__<key>`;
   - for a regulated survey, submit one under-18 response too: it must add 1 to
     `meta.purged_response_count` and appear nowhere else.
5. Scores appear in the "Product scores" dashboard under the new `study_key`, once 30 respondents share a cell.
   For the survey's own wide table, add `marts.mart_survey__<key>` as a dataset in Superset.
   (There is no `make superset-clone` yet.)

A second study as a worked example: [`config/examples/limesurvey_ihut.yml`](../config/examples/limesurvey_ihut.yml),
tested end to end against a fake LimeSurvey in `tests/e2e/test_limesurvey_pull.py`. A timed run against a real
LimeSurvey (the brief's SC7: under 2 hours) has not been done.

## The survey file

`config/schema/survey.schema.json` gives editors completion and checks (regenerate with `make config-schema`).
With the YAML language server, add `# yaml-language-server: $schema=../schema/survey.schema.json` as the first
line. Top-level keys: `spec_version`, `survey_key`, `display_name`, `owner`, `status`, `regulated`, `study`,
`source`, `languages`, `screener`, `respondent`, `pii`, `hidden_fields`, `scales`, `questions`, `quality`,
`reporting`, `nlp`, `retention`. Their meaning is in section 5.1 of the [project brief](project-brief.md).
An unknown or duplicated key is an error.

## Changing a survey that already has data

| Change | What to do |
| --- | --- |
| Reworded question | Add a `labels` entry with a new `from` date. |
| Renamed source field | Add a `source_fields` entry: close the old one with `until`, start the new one with `from`. |
| New question | New key; earlier responses have no value for it. |
| Removed question | Keep the entry and set `effective_to`. |
| Different scale or type | New key (rule 6). |

## When something is wrong

| Rule | Severity | Meaning and fix |
| --- | --- | --- |
| `R001_unknown_survey` | held | No file maps the source survey id: add it to `source.survey_ids`. |
| `R010_unmapped_field` | warning | A field arrives that no question maps. Map it or ignore it (`make drift`). |
| `R012_unmapped_label` | answer excluded | An answer text is missing from the scale's `labels`. |
| `R020_future_timestamp` | held | The source's clock is ahead. |
| `R021_before_survey_start` | warning | Submitted before the first `labels[].from`. |
| `R022_outside_field_dates` | warning | Outside `study.field_start` / `field_end`. |
| `R023_unknown_product` | held | The product code is not in `study.products`. |

Held responses are accepted on the next run once the file is fixed. A consent or age answer whose text is not
in the question's `options` fails closed: the response is deleted, not held. Check the option texts with one
test response before field work starts.
