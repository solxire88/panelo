# connectors

Pull connectors. Each client turns a source's answers into the common envelope (ADR 0016); `sync` writes
them to `raw` as `ingest_rw`, one batch per page.

- `limesurvey`: RemoteControl 2 (`export_responses`), pulled every 5 minutes, with a daily reconciliation.
- `formbricks`: management API, daily reconciliation of what the webhooks missed.
- `google_forms`: `forms.responses.list`, daily reconciliation of what `integrations/google_forms/Code.gs` missed.

Not tested against a live LimeSurvey, Formbricks management API or Google account: the tests use fakes that
follow the published API shapes.
