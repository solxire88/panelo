# infra

- `deploy/`: Dockerfiles, Caddyfile, Postgres init script and helper scripts (`make up` builds from here).
- `superset/`: Superset settings, metric definitions and the dashboard as code (`make superset-assets` regenerates it).

`secrets/` stays at the repository root (gitignored files, mounted by `docker-compose.yml`).
