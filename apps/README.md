# apps

Things that run: `receiver` (webhook intake), `orchestration` (Dagster) and `generator` (synthetic webhooks). Each has its own
`src/`, `tests/` and README. Apps import from `packages/`; nothing in `packages/` imports an app.
