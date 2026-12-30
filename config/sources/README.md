# config/sources

One file per source instance that is **pulled** (LimeSurvey) or **reconciled** (LimeSurvey, Formbricks,
Google Forms), and per file-upload instance: `<instance>.yml`, with no secrets in it. Webhook-only sources
need no file. Copy one from [`examples/`](examples/) and put the named secret in `secrets/sources/<name>`
(`chmod 644`; the Docker stack mounts that folder into `dagster-code`, so nothing else changes).
