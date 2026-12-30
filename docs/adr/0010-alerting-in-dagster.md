# 0010. Alerts are evaluated in Dagster from stored facts

- Status: accepted
- Date: 2026-12-26
- Deciders: project owner

## Decision

Every 5 minutes one job writes `meta.source_health` and evaluates the alert rules of brief 9.2 from `meta`,
`raw` counts, quarantine and purge counts. An alert opens once per `(rule, scope)` in `meta.alert_event`, is
re-sent every 60 minutes and resolves itself. Delivery is a Slack webhook and/or SMTP; a failed delivery is
retried at the next evaluation. An external monitor gets an hourly heartbeat, so a dead Dagster is noticed.

Additions to the brief: `source_silent` (a source expecting at least 12 events an hour sends none for 25
minutes), because `volume_drop` on a sliding hour cannot fire within SC11's 30 minutes. Not implemented:
`reconcile_gap` (the reconciliation does not yet record the source's count).

## Considered and rejected

An external monitoring stack (Prometheus and Alertmanager): more containers than the rules are worth here.

## Confirmation

`tests/e2e/test_health_and_alerts.py`. No alert has been sent to a real Slack workspace or mail server.
