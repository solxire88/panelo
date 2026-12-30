# Changelog

## Unreleased

- P3: versioned question history; per-survey wide marts; LimeSurvey pull, Google Forms push, CSV/Excel upload
  and daily reconciliation; full config model, JSON Schema, unmapped-field listing, replay checksums;
  onboarding guide.
- P4 (part): study dimensions; JAR penalty, field disposition, quota, drop-off, quality and attribute marts;
  three more dashboards; nightly build; metric definitions. No NLP, no panel-profile import.
- P5: health snapshots, alerts, heartbeat, read-only health app.
- P6 (part): `make demo`, backup and restore, runbook, privacy notes.
- The project is shown as Panelo: logo, colours and locally served fonts in the health app and Superset
  (names of packages, database objects and paths are unchanged); README with screenshots and flow animations.
- Superset dashboards redesigned: 32 charts instead of 11, a banner that links the four pages, filters, section
  titles, one fixed colour per product, light and dark mode. New charts include a radar and heatmap of attribute
  ratings, stacked just-about-right shares, weekly trends, quota progress and answers per question.
- The demo survey now has quota targets (invented, 600 completes in all), so quota progress has something to show.
- Fixed: re-running `superset-init` updated the dashboards but left charts, datasets and the `bi_ro` password as first
  imported. It now overwrites all of them.
- Fixed: the reporting minimum in the Superset metrics was always 30, because the generator looked for the survey
  configs in the wrong folder. It now follows `reporting.min_cell_size`.
- Fixed: the 5-minute monitor job failed on a fresh stack until the first transform run had built the dbt tables.

## Before

P0 to P2: skeleton, signed webhook intake, dbt models and the product-scores dashboard, age and consent gate,
pseudonymization, quarantine, quality flags, erasure, retention tokenization.
