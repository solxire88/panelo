<p align="center">
  <img src="docs/images/banner.png" alt="Panelo: privacy-first survey data pipeline" width="100%">
</p>

<h1 align="center">Panelo</h1>

<p align="center">
  <b>Privacy-first survey data pipeline</b><br>
  Survey responses in, clean pseudonymized tables out. One YAML file per survey.
</p>

<p align="center">
  <a href="https://github.com/solxire88/survey-feedback-pipeline/actions/workflows/ci.yml"><img src="https://github.com/solxire88/survey-feedback-pipeline/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-00736B" alt="License: Apache-2.0"></a>
</p>

Panelo takes responses from Formbricks, LimeSurvey, Google Forms and CSV/Excel files, checks age and consent
before anything is transformed, and publishes research dashboards in Superset. It is self-hosted, with one
deployment per company, and is designed to deliver fresh data within 15 minutes.

The demo's client (Halden Research), study, products and responses are **fictional and synthetic**. The project
was built and tested with that data and with fake sources; no live LimeSurvey, Google or Formbricks management
API has been used.

## Contents

- [How it works](#how-it-works)
- [Demo video](#demo-video)
- [Screenshots](#screenshots)
- [Quickstart](#quickstart)
- [Using it](#using-it)
- [Layout](#layout)
- [Documentation](#documentation)
- [Status](#status)
- [License](#license)

## How it works

### 1. Intake to raw

Webhooks and uploads pass through Caddy to the receiver, which verifies them and appends them to the `raw`
schema. LimeSurvey is pulled by Dagster every 5 minutes. Repeated deliveries are stored once.

![Animation: events from Formbricks, Google Forms, CSV upload and LimeSurvey reach the raw schema; a request with a bad signature is rejected](docs/images/flow/intake-to-raw.gif)

### 2. Age and consent gate

The first step of every transform run. Responses from people under 18 or without consent are deleted from every
layer, and only a daily count is kept. What passes is pseudonymized (HMAC), its free text redacted and its
personal values banded. Pseudonymized data is still personal data.
[Why the gate deletes](docs/adr/0013-regulated-research-gate.md).

![Animation: events pass the gate and are protected before dbt may read them; others are deleted and counted](docs/images/flow/consent-gate.gif)

### 3. Models, marts and readers

dbt builds staging, intermediate, core and marts. Records that break a blocking quality rule are held in
`quarantine` with the reason. Superset reads `marts` only, as a read-only role; the health app shows run, check
and count tables and never selects respondent data.

![Animation: passed events move through the dbt layers to marts and Superset; held records go to quarantine, which the health app counts](docs/images/flow/layers-to-dashboards.gif)

### The whole picture

![Architecture: sources, edge, Postgres schemas, Dagster jobs and readers](docs/figures/architecture.svg)

## Demo video

A 48-second walkthrough of the four Superset dashboards and the health app, recorded from a local `make demo` run.
Everything shown is synthetic. Click the picture to play it.

<a href="docs/images/demo.mp4"><img src="docs/images/demo-poster.png" alt="Demo video: Product scores dashboard"></a>

To record it again after changing a dashboard, run `make demo`, then `python3 scripts/record-demo.py`.

## Screenshots

Taken from a local `make demo` run. Everything shown is synthetic. Click an image to open it in full.

### Dashboards (Superset)

Each page answers one question. A score with fewer than 30 respondents is hidden, and `N/A` marks a group too small
to report.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/screens/superset-product-scores.png"><img src="docs/images/screens/previews/superset-product-scores.png" alt="Product scores dashboard"></a>
      <br><b>Product scores</b><br>Which product do people like, and would they buy it? Liking, purchase intent and how opinion splits, by product, sample source and respondent group.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/screens/superset-jar-penalty.png"><img src="docs/images/screens/previews/superset-jar-penalty.png" alt="JAR penalty dashboard"></a>
      <br><b>JAR penalty</b><br>What should change in each product? Sensory profile, just-about-right shares and the liking lost.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/screens/superset-fieldwork.png"><img src="docs/images/screens/previews/superset-fieldwork.png" alt="Fieldwork dashboard"></a>
      <br><b>Fieldwork</b><br>Is fieldwork on track? Screening, completes and incidence by week, and progress against quota targets.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/screens/superset-response-quality.png"><img src="docs/images/screens/previews/superset-response-quality.png" alt="Response quality dashboard"></a>
      <br><b>Response quality</b><br>Can we trust the answers? Reportable share, quality flags by week and answers per question.
    </td>
  </tr>
</table>

### Pipeline health

Every table in this app shows the SQL behind it.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/screens/health-overview.png"><img src="docs/images/screens/health-overview.png" alt="Health overview"></a>
      <br><b>Overview</b><br>One status per survey and the open alerts. <code>no_baseline</code> means there is not yet a week of history to compare with; the alert reports the under-age and no-consent responses the demo sends on purpose.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/screens/health-runs.png"><img src="docs/images/screens/health-runs.png" alt="Runs"></a>
      <br><b>Runs</b><br>Each transform run with its row counts.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/screens/health-quality.png"><img src="docs/images/screens/health-quality.png" alt="Data quality"></a>
      <br><b>Data quality</b><br>The latest result of every dbt test and Soda check.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/screens/health-privacy.png"><img src="docs/images/screens/health-privacy.png" alt="Privacy"></a>
      <br><b>Privacy</b><br>What the gate deleted, as counts only.
    </td>
  </tr>
</table>

### Orchestration (Dagster)

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/screens/dagster-graph.png"><img src="docs/images/screens/dagster-graph.png" alt="Asset graph by group"></a>
      <br><b>Asset graph</b><br>The assets by group, from <code>raw</code> to <code>marts</code>.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/screens/dagster-runs.png"><img src="docs/images/screens/dagster-runs.png" alt="Dagster runs"></a>
      <br><b>Runs</b><br>Started by the sensor, the schedules and by hand.
    </td>
  </tr>
</table>

## Quickstart

You need Docker with Compose v2, `make` and [uv](https://docs.astral.sh/uv/) (for the demo data), about 5 GB of
RAM and 10 GB of disk.

```bash
git clone https://github.com/solxire88/survey-feedback-pipeline.git
cd survey-feedback-pipeline
make demo        # builds and starts the stack, then sends and transforms 90 days of synthetic responses
```

`make up` does the same without the demo data: it creates missing secrets, builds, migrates the database and
returns when every service is healthy.

| Service | URL (dev) | Login |
| --- | --- | --- |
| Superset | <http://superset.localhost:8080> | `admin` / contents of `secrets/superset_admin_password` |
| Health | <http://health.localhost:8080> | `admin` / contents of `secrets/caddy_basic_auth_password` |
| Dagster | <http://dagster.localhost:8080> | `admin` / contents of `secrets/caddy_basic_auth_password` |
| Webhooks | `http://hooks.localhost:8080/hooks/formbricks_main` | signed requests only (`secrets/formbricks_main_webhook_secret`) |
| Postgres | `127.0.0.1:5432`, database `warehouse` | `postgres` / contents of `secrets/postgres_superuser` (operators only) |

If `make demo` cannot reach `hooks.localhost`, point that name at `127.0.0.1` in your hosts file.

```bash
make ps          # status
make down        # stop (data kept)
make reset       # stop and delete all data volumes (asks first)
```

Everything is bound to `127.0.0.1`; Caddy is the single entry point for the web UIs. Secrets are files in
`secrets/` (gitignored), created by `make secrets`. Ports and hostnames are set in `.env` (copy `.env.example`).

## Using it

**Add a survey.** One YAML file in `config/surveys/` ([format](config/README.md),
[guide](docs/onboarding-a-survey.md)), no code.

```bash
make config-validate    # check the files; no database needed (CI runs it too)
make load-config        # store them in the meta tables that dbt reads
```

**Send events.** `uv run survey-generator --count 25 --rate 40 --url http://hooks.localhost:8080/hooks/formbricks_main`
sends signed synthetic responses; sending them again stores nothing new. Keep `--rate` under the receiver's limit
of 50 requests per second per source. `make e2e-idempotency` checks this on the running stack: 1,000 events plus
15% repeats, with the receiver restarted mid-run.

**Transforms run by themselves.** A Dagster sensor looks for new events every 60 seconds and starts
`transform_15min` when no run is in progress and at least 5 minutes have passed since the last one (2 minutes
when more than 2,000 events wait). To build by hand:

```bash
make dbt                          # dbt build as transform_rw: models and their tests
make dbt ARGS="run --select fact_answer"
```

**Roles.** `ingest_rw` can only insert, `transform_rw` reads `raw` and owns the dbt schemas, `bi_ro` reads
`marts` only ([ADR 0002](docs/adr/0002-single-postgres-schemas-and-roles.md)).

**Development.**

```bash
uv sync                      # create .venv with all workspace packages and dev tools
uv run pre-commit install    # run checks on every commit
uv run pytest                # database tests need `make up` and skip with a message otherwise
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

## Layout

```text
apps/                         things that run; each has its own entrypoint and image
  receiver/                     FastAPI webhook receiver: verifies signatures, appends raw events
  orchestration/                Dagster definitions (assets, sensors, schedules)
  generator/                    synthetic respondents as signed Formbricks webhooks, with ground truth
  health/                       read-only health pages (and the logo and fonts)
packages/                     shared libraries; apps import them, they never import apps
  pipeline_common/              survey config model, validation and loader; database helper
  privacy/                      the age and consent gate, pseudonymization, redaction, erasure, retention
  connectors/                   LimeSurvey, Formbricks and Google Forms clients; the sync into raw
integrations/google_forms/      the Apps Script that posts form submissions
transform/                    dbt project: staging, intermediate, core, marts and quarantine models
db/                           Alembic migrations (raw SQL) and roles.sql (grants)
config/                       one YAML file per survey, pulled-source settings, JSON Schema
quality/soda/                 data contracts
infra/
  deploy/                       Dockerfiles, Caddyfile, Postgres init script, helper scripts
  superset/                     Superset settings and theme, metric definitions, dashboards as code
tests/                        contract and end-to-end tests against a real Postgres, shared helpers
docs/                         project brief, figures, images, ADRs
secrets/                      one file per secret, gitignored; *.example files document each one
```

## Documentation

| Document | What it covers |
| --- | --- |
| [Project brief](docs/project-brief.md) | Scope, plan and phases |
| [Decisions](docs/adr/README.md) | Architecture decision records |
| [Onboard a survey](docs/onboarding-a-survey.md) | One YAML file, no code |
| [Runbook](docs/runbook.md) | Alerts, backup and restore (`make backup`, `make restore`), replay (`make replay`) |
| [Privacy](docs/privacy.md) and [DPIA template](docs/dpia.md) | What is collected, kept and deleted |
| [Metric definitions](docs/metrics.md) | How each number is computed and when it is hidden |
| [Changelog](docs/changelog.md) | What changed |

## Status

Before a first release. Phases P0 to P3 and P5 of the plan are built; of P4 everything except free-text NLP
([why](docs/nlp.md)) and the panel-profile import; of P6 the demo, backup and restore. The repository and code
names still say `survey-feedback-pipeline`.

## License

[Apache-2.0](LICENSE). The bundled fonts (Schibsted Grotesk, Public Sans, IBM Plex Mono) are under the SIL Open
Font License; their licence texts are [next to them](apps/health/src/health/static/fonts).
