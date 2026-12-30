# 0001. Stack choice

- Status: accepted
- Date: 2026-11-24
- Deciders: project owner
- Related: [0002](0002-single-postgres-schemas-and-roles.md), 0012 (dbt 1.x vs 2.0, planned)

## Context and problem statement

The pipeline turns survey responses from Formbricks, LimeSurvey, Google Forms and CSV/Excel files into
clean, pseudonymized, analysis-ready data within 15 minutes. It is single-tenant, deployed once per client
on one Linux VM, and operated by one part-time developer. The demo handles possibly sensitive data
(smoking habits, GDPR art. 9), so nothing in the data path may call a closed or paid service.

The stack has to meet five constraints:

1. Open source, with licenses that allow reselling deployments.
2. Runs on one 16 GB machine (about 7 GB at peak, during the nightly NLP job).
3. Operable by a client's own IT with Docker knowledge, with no Kubernetes or managed cloud.
4. Recognized by clients and reviewers, because the project doubles as a portfolio piece.
5. Business logic stays in plain Python and SQL, so the orchestrator can be replaced.

## Decision drivers

- Fewest moving parts that still give tests, lineage, retries and dashboards as code.
- One language (Python) for the receiver, orchestration, privacy and NLP code.
- Every component testable in CI against synthetic data.

## Decision

| Layer | Choice | Rejected alternative | Why rejected |
| --- | --- | --- | --- |
| Ingestion | FastAPI + Pydantic v2, Uvicorn | Airbyte | About 10 containers and several GB of RAM for 4 sources; weak at receiving webhooks |
| Pull connectors | Small Python clients in Dagster assets | dlt | An extra abstraction for two endpoints. Revisit at 5+ pull sources |
| Storage | Postgres 17 | DuckDB | Single writer; concurrent webhook writes and BI reads are unsafe; no roles |
| Transform | dbt-core 1.11 + dbt-postgres 1.11 | SQLMesh | Smaller ecosystem and lower client recognition |
| Orchestration | Dagster 1.12.x | Airflow | Task-centric, heavier, weaker dbt asset lineage |
| Data quality | dbt tests as gates + Soda Core 4 contracts on `core` | Great Expectations | Verbose, heavy configuration for one developer |
| PII detection | Presidio + spaCy FR/EN models | Regex only | Misses names and addresses inside free text |
| NLP | `lingua`, multilingual sentence-transformers, XLM-R sentiment, CPU only | Local LLM (Ollama) | 4–8 GB RAM, slow on CPU, non-deterministic output is hard to test |
| BI | Apache Superset 6.1.x | Metabase OSS | Dashboards as code (serialization) is a paid feature |
| Health app | FastAPI + Jinja2 + HTMX + Chart.js | Streamlit | Hard to style, weak auth, reruns the script on every interaction |
| Deployment | Docker Compose + Caddy | Kubernetes + Helm | Operations overhead a single-tenant client does not need |
| Secrets | Docker secrets files + `sops`/`age` | HashiCorp Vault | An extra service to operate; BSL license since 2023 |
| Migrations | Alembic with raw SQL | Letting dbt create everything | dbt would drop and recreate tables that hold the only copy of raw events |
| Python tooling | `uv` workspace, ruff, mypy strict, pytest | pip + poetry | One lockfile for 8 packages; fast CI |

Pins: exact versions in `uv.lock`, Docker images by digest in `docker-compose.yml`, dbt packages in
`packages.yml`. One component is upgraded per pull request.

### Version check (2026-11-24)

The brief's baseline pins were checked against public release pages on the day this ADR was written.

| Component | Finding | Action |
| --- | --- | --- |
| dbt-core | 1.12 reached GA in August 2026; patch releases up to 1.12.7 were listed | **Superseded at task 12: pinned to 1.11.x** (see the Dagster row) |
| dbt-postgres | Sources disagreed on its version number (1.10.x and 1.11.x both appeared); it is versioned separately from dbt-core | **Settled:** dbt-postgres 1.11.0, which accepts dbt-core from 1.8 up to 2.0. Pinned in `uv.lock` |
| Dagster | 1.12.x line is current (1.12.22 was the newest seen). `dagster-dbt` was documented to support dbt-core 1.11; support for 1.12 was **not confirmed** | **Resolved at task 12: dbt-core 1.12 is NOT supported.** `dagster-dbt` 0.28.22 (the release that pins `dagster==1.12.22`) declares `dbt-core<1.12`; the 0.29 line declares `<1.13` but needs `dagster==1.13`. Fallback taken: dbt-core 1.11.17 with dbt-postgres 1.11.0 and Dagster 1.12.22. Side effect: dbt-core 1.11 needs `pathspec<0.13`, so mypy stays on 1.x (`mypy>=1.19,<2`). Revisit when Dagster 1.13 is adopted |
| Superset | 6.1.0 released 2026-05-13 | Pin 6.1.x |
| Soda Core | v4 line, first release January 2026, notes list versions into the 4.3x range. v4 replaced the checks language with contracts | Pin exactly at P2. Soda is first on the cut list |
| Postgres 17, Presidio 2.2.x, spaCy 3.8, Caddy 2.x | Not re-checked | Verify when each is first installed (tasks 3 and P2) |

Sources: [dbt Core v1.12 GA](https://www.getdbt.com/blog/dbt-core-v1-12-is-ga),
[Superset 6.1.0 release](https://github.com/apache/superset/releases/tag/6.1.0),
[Dagster releases](https://github.com/dagster-io/dagster/releases),
[Soda Core release notes](https://docs.soda.io/soda-v4/release-notes/soda-core-release-notes),
[Dagster joins Prefect](https://dagster.io/blog/prefect-is-acquiring-dagster).

## Consequences

Good:

- Six long-running containers plus Caddy cover everything; a client can run it on one VM.
- Every layer has a tested, widely known tool, so reviewers and clients recognize the stack.
- Dashboards, models and config are all text in git, so the demo rebuilds from a clean clone.

Accepted costs and risks:

- **Dagster ownership.** Prefect announced the acquisition of Dagster Labs in July 2026 and said the
  open-source license and roadmap continue. Mitigation: orchestration code stays a thin layer over plain
  Python packages and dbt, so Dagster can be replaced. The deal's closing was not confirmed in the sources checked.
- **dbt 2.0.** The brief records a Rust-based dbt 2.0. This ADR starts on the Python 1.12 line, which
  `dagster-dbt` supports; the decision is re-evaluated in ADR 0012 at P6. That 2.0 release was not
  independently verified here.
- **Version drift.** Several components moved quickly in 2026. The version check above is repeated at each phase start.
- **Superset's weight.** Superset is the heaviest container; dashboards are rebuilt from files, so it can be swapped for a lighter BI tool if a client demands it.

## Confirmation

- CI runs `uv lock --check`, ruff, mypy strict and pytest on every pull request (task 5).
- `docker compose config` validates the Compose file in CI, and `make up` reaches all-healthy in under 5 minutes (task 3).
- The version table above is updated whenever a pin changes.
