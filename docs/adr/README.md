# Architecture decision records

One file per decision, in [MADR](https://adr.github.io/madr/) form: context, options, decision,
consequences, and how the decision is confirmed. Files are named `NNNN-title.md` with four digits.

Rules:

- A decision that changes gets a new ADR; the old one is marked `superseded by NNNN`, never deleted.
- Every new architecture decision gets an ADR in the same pull request.
- Statuses: `proposed`, `accepted`, `superseded`, `rejected`.

| ADR | Title | Status | Written in |
| --- | --- | --- | --- |
| [0001](0001-stack-choice.md) | Stack choice | accepted | P0 |
| [0002](0002-single-postgres-schemas-and-roles.md) | Single Postgres with schema and role separation | accepted | P0 |
| [0003](0003-ingestion-contract-and-dedupe.md) | Ingestion contract and dedupe key | accepted | P1 |
| [0004](0004-incremental-cursor-and-single-run.md) | Incremental cursor on screening time; one transform run at a time | accepted | P1 |
| 0003 | Ingestion contract and dedupe key | planned | P1 |
| 0004 | Incremental strategy with overlap window | planned | P1 |
| [0005](0005-scd2-from-config-history.md) | SCD2 from config history, no dbt snapshots | accepted | P3 |
| 0006 | Quarantine as model logic | planned | P2 |
| [0007](0007-pseudonymization-in-python-with-hmac.md) | Pseudonymization in Python with a keyed hash | accepted | P2 |
| [0008](0008-raw-mutability-limited-to-privacy-jobs.md) | Raw is immutable except for three audited privacy jobs | accepted | P2 |
| [0009](0009-google-forms-push-and-file-intake.md) | Google Forms push through Apps Script; files through the receiver | accepted | P3 |
| [0010](0010-alerting-in-dagster.md) | Alerts evaluated in Dagster from stored facts | accepted | P5 |
| [0011](0011-read-only-health-app.md) | A read-only health app with its own role | accepted | P5 |
| 0009 | Google Forms via Apps Script | planned | P3 |
| 0010 | Theme taxonomy over topic modelling | planned | P4 |
| 0011 | Alerting in Dagster, not the web app | planned | P5 |
| 0012 | dbt 1.x versus 2.0 | planned | P6 |
| [0013](0013-regulated-research-gate.md) | A regulated-research gate that deletes, before any transform | accepted | P2 |
| [0014](0014-repository-layout.md) | Repository layout: apps, packages, infra | accepted | P2 |
| [0015](0015-wide-marts-built-by-a-post-hook.md) | Per-survey wide marts built by a post-hook | accepted | P3 |
| [0016](0016-common-envelope-and-pull-connectors.md) | One common envelope in raw; pulls screen before re-reading | accepted | P3 |

The planned titles come from the project brief, section 10.
