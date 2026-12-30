# 0002. Single Postgres cluster with schema and role separation

- Status: accepted
- Date: 2026-11-24
- Deciders: project owner
- Related: [0001](0001-stack-choice.md), 0008 (raw mutability, planned), [0013](0013-regulated-research-gate.md)

## Context and problem statement

The pipeline stores raw survey payloads (which may contain identifiers and free text), pseudonymization
keys, derived warehouse tables, run metadata and an audit trail. Some of that state can never be
recomputed (raw events, privacy tables, audit rows). The rest can always be rebuilt from raw plus config.
Different components need very different access: the receiver only inserts, Superset only reads
aggregates, the health app only reads status, and only a few jobs may delete personal data.

Question: how many databases, and how do we keep the access boundaries real instead of conventional?

## Decision drivers

- Least privilege: a compromised BI user must not reach raw data or pseudonymization material.
- Safe rebuilds: `dbt build --full-refresh` and `make replay` must be unable to destroy state that has no other copy.
- One engine to operate, back up and restore on one VM.
- Boundaries that a test can prove.

## Considered options

1. **One cluster, seven schemas, six roles (chosen).**
2. One database per layer (raw, warehouse, privacy).
3. One shared schema with naming conventions only.
4. Let dbt create and own every table.

## Decision

Use **one Postgres 17 cluster** and one warehouse database. Dagster and Superset each get their own
database in the same cluster for their internal metadata, and nothing else shares those.

### Ownership

| Schema | Owner | Holds | Rebuildable from raw + config |
| --- | --- | --- | --- |
| `raw` | Alembic | Every received payload, until the age and consent gate or an erasure removes it | No |
| `privacy` | Alembic | HMAC respondent keys, redacted text, erasure requests, suppression list | No |
| `meta` | Alembic | Config history, run log, source health, test results, alerts, purged-response counts | No |
| `audit` | Alembic | Append-only log of privacy actions (trigger blocks update and delete) | No |
| `staging`, `intermediate` | dbt | Parsed, typed, mapped records | Yes |
| `quarantine` | dbt | Rows failing blocking rules, with reasons | Yes |
| `core`, `marts` | dbt | Facts, dimensions, BI tables | Yes |

Alembic owns the schemas that hold irreplaceable state, using versioned raw-SQL migrations. dbt owns
only what it can rebuild, so a full refresh can never touch `raw`, `privacy`, `meta` or `audit`.

### Roles

| Role | Can read | Can write | Used by |
| --- | --- | --- | --- |
| `ingest_rw` | nothing | `insert` on `raw.ingest_batch`, `meta.ingest_rejection`, and on `raw.response_event` for the columns the receiver sets only (not `screen_state` or `screened_at`, migration 0004); `update` on `raw.ingest_batch` only (a pull batch sets `finished_at` and `status` when it ends) | receiver, pull assets |
| `transform_rw` | `raw`, `privacy`, `meta` | dbt-owned schemas; may create temporary tables (dbt incremental models stage rows in one, migration 0002); `insert`/`update` on `privacy.event_respondent`, `privacy.text_redaction`, `meta.*` | Dagster code location, dbt |
| `privacy_admin` | all | `delete` on `raw`, `privacy`, dbt schemas; `update` on `raw.response_event`; `insert` on `audit` and `meta.purged_response_count` | age and consent gate, erasure, retention jobs only |
| `bi_ro` | `marts` | nothing | Superset |
| `health_ro` | `meta`, a quarantine counts view, `privacy` status views (no keys) | nothing | health app |
| `backup` | all (`pg_read_all_data`) | nothing | `pg_dump` |

Rules that go with it:

- No application connects as the superuser.
- `create` on the `public` schema is revoked.
- Default privileges are set so new dbt tables inherit the right grants.
- `ingest_rw` has no `select`, so the receiver uses plain `INSERT ... ON CONFLICT DO NOTHING` without `RETURNING`, and **without a conflict target**: `ON CONFLICT (dedupe_key)` makes Postgres check `select` on that column, which `ingest_rw` lacks (found by a task 4 test).
- Roles are created by the first Alembic migration with passwords read from secret files; it never changes the password of an existing role (roles are cluster-wide). Grants live in `db/roles.sql`, applied by that migration. A later grant change is a new migration.
- Migrations run as the superuser through the one-shot `migrate` container: it is an operator tool that must create roles and schemas, not an application.

## Consequences

Good:

- One backup, one restore, one connection string family; `pg_dump` of one database plus the two metadata databases covers everything.
- A destructive dbt run cannot reach irreplaceable data: `transform_rw` has write grants on the dbt-owned schemas, and on `raw`, `audit` and most of `privacy` it has none (it can only read them, plus insert into the two `privacy` tables the pipeline fills).
- Access boundaries are tested, not documented: a test connects as `bi_ro` and asserts `select` on `raw.response_event` fails.

Accepted costs:

- Isolation rests on grants inside one cluster. A superuser mistake or a bad default-privilege setting can break it; the boundary tests run in CI to catch this.
- Everything shares one machine's I/O, so a heavy nightly job can slow dashboards. The nightly NLP job is scheduled at 02:30 for that reason.
- Pseudonymized data in `core` and `marts` is still personal data, so schema separation does not remove the need for retention, erasure and access control there. See ADR 0013.

## Why not the alternatives

- **One database per layer:** cross-database queries in Postgres need foreign data wrappers, which breaks dbt lineage and complicates the erasure transaction that spans raw, privacy and the warehouse. Backups also multiply.
- **Naming conventions only:** nothing stops a BI user from reading raw data, and a convention cannot be proven by a test.
- **dbt owns everything:** dbt drops and recreates the tables it manages, which would destroy the only copy of raw events and the audit trail.

## Confirmation

- Task 4 added `packages/pipeline_common/tests/test_migrations.py`: it acts as `bi_ro` (via `SET ROLE`) and asserts `select` on `raw.response_event` fails, that `ingest_rw` cannot read any table, and that `transform_rw` cannot change `raw`. Marker `db`: needs a reachable Postgres, skipped otherwise.
- P2 extends this: `bi_ro` cannot read `raw` or `privacy`, `health_ro` cannot read keys, and the SC9 scan finds no direct identifiers in `core` or `marts`.
- The role table above is updated in the same pull request as any change to `db/roles.sql`.
