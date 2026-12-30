# Runbook

Where to look first: the health app (`health.<host>`: Overview), then Dagster (`dagster.<host>`: Runs).

| Alert or symptom | What it means | What to do |
| --- | --- | --- |
| `freshness_breach` | Events wait longer than target + 10 min | Dagster: is the daemon running, is a run stuck or failing? `make logs SERVICE=dagster-code`. |
| `volume_drop`, `source_silent` | Far fewer events than this hour usually has | Check the webhook in the source tool, then `make logs SERVICE=receiver`; after a fix run the job `reconcile`. |
| `run_failed` | Two transform runs failed | Open the run in Dagster. A failed run changes nothing for readers; rerun after the fix. |
| `test_failure` | A dbt test or Soda check fails | Health app, Data quality. Do not publish numbers from the affected table until it passes. |
| `quarantine_spike` | Responses are held | Health app, Quarantine; rule meanings in [onboarding](onboarding-a-survey.md). |
| `pending/<survey id>` | Events cannot be screened (no survey file maps them) | Add the id to `source.survey_ids`. Unmapped events are deleted after 7 days. |
| `screener_purge_spike` | The gate deletes unusually many | Check panel targeting, and that the consent and age option texts match the form. |
| `signature_failures` | Many rejected requests | Wrong or rotated webhook secret, or someone probing the endpoint. |
| `erasure_overdue` | A request is not completed after 7 days | Run the job `erasure`; see its log. The legal limit is 30 days. |
| No heartbeat (external monitor) | Dagster is down | `make ps`, `make logs SERVICE=dagster-daemon`. |

## Routine

- **Backup:** `make backup` nightly at 03:00 (cron on the host). Set `AGE_RECIPIENT` and `RCLONE_REMOTE`.
  Back up `secrets/` separately and encrypted: without `hmac_key_v1` respondents cannot be linked or erased.
- **Restore:** on a new host: restore `secrets/` and `config/`, `make up`, then
  `make restore FROM=backups/<timestamp> LEDGER=backups/<newest>` (the ledger re-applies erasures filed since
  that backup), run the job `reconcile`, then `make replay` with Dagster's daemon stopped.
- **Drill:** once per release and quarterly. Last drill: 2026-12-26, on a development container, restore of a
  backup with about 900 responses: identical row counts and checksums, and a newer erasure was re-applied.
  A timed drill on a production-like host has not been done.
- **Erasure request:** `privacy-admin erase` in `dagster-code` with the panelist id on standard input; the
  sensor runs it within a minute.
- **Replay check:** `docker compose stop dagster-daemon && make replay && docker compose start dagster-daemon`.
