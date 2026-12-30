# 0011. A small read-only health app with its own role

- Status: accepted
- Date: 2026-12-26
- Deciders: project owner

## Decision

`apps/health` serves six server-rendered pages (no JavaScript). It connects as `health_ro`, which can select
the run, check, health, alert and purge-count tables, the quarantine tables and two views of counts and
statuses, in a read-only transaction. It has GET routes only and sits behind Caddy basic auth. Every table
shows the SQL that produced it.

## Considered and rejected

Grafana on the `meta` tables (the brief's fallback): another service to configure for the same six tables.

## Confirmation

`apps/health/tests/test_app.py`, `tests/e2e/test_health_and_alerts.py`.
