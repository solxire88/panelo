# 0014. Repository layout: apps, packages, infra

- Status: accepted
- Date: 2026-12-13
- Deciders: project owner
- Related: [0001](0001-stack-choice.md)

## Context and problem statement

Every Python unit lived in `packages/`, whether it was a library or something that runs. Test helpers, one-off
scripts, container files and the dashboard were spread over `testsupport/`, `tools/`, `deploy/` and `bi/`. It was
hard to tell at a glance what runs and what is shared.

## Decision

- `apps/` holds things that run (`receiver`, `orchestration`, `generator`). `packages/` holds shared libraries
  (`pipeline_common`, `privacy`). Apps import packages; packages never import apps.
- `infra/` holds `deploy/` (Dockerfiles, Caddy, Postgres init, helper scripts) and `superset/` (settings, metrics,
  dashboard as code).
- `tests/support/` replaces `testsupport/`; `scripts/` replaces `tools/`.
- Left where the tools expect them: `transform/` (dbt), `db/` (Alembic), `config/`, `docs/`, and `secrets/`
  (gitignored files mounted by Compose; moving them would touch every secret path for no gain).
- Not adopted: one `modules/` folder around everything. It adds a path level without telling the reader more.

## Consequences

- Workspace members are `apps/*` and `packages/*`; ruff, mypy and pytest cover both.
- Each app or package keeps its own `README`, `src/` and `tests/`; tests that cross units stay in `tests/`.
- Dockerfiles copy the same relative paths, so the container layout mirrors the repository.
