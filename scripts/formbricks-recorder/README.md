# Formbricks fixture recorder

A throwaway Formbricks 6.2.3 used **only** to record real webhook payloads for the contract tests
(`tests/contract/fixtures/formbricks/`). It is not part of the product stack and shares nothing with
the root `docker-compose.yml`.

It is a subset of Formbricks' own compose file: app, migration job, pgvector Postgres, Valkey and
SpiceDB (v6 refuses to start without SpiceDB). Cube and Hub are left out; the app's env validation
only needs inert placeholder values for them. Needs about 3 GB of disk for images.

## Re-record

```bash
cd scripts/formbricks-recorder
# 1. .env (gitignored): random secrets, see docker-compose.yml for the names it reads
#    FB_DB_PASSWORD FB_AUTH_SECRET FB_ENCRYPTION_KEY FB_CRON_SECRET FB_AUTHZED_TOKEN FB_SPICEDB_DB_PASSWORD
docker compose up -d                        # wait for http://localhost:3055/health
# 2. open http://localhost:3055 (use "localhost", not 127.0.0.1: auth checks the origin), sign up,
#    create the organization, then Organization settings > API keys > add a key with "Manage"
#    access to the workspace. Put it in .env as FB_API_KEY.
python record.py setup                      # creates the survey (survey.json) and the webhook
python record.py send                       # two synthetic respondents, four events each
python record.py export                     # writes tests/contract/fixtures/formbricks/
docker compose down                         # add -v to delete the Formbricks data too
```

`captured/`, `.env` and `state.json` are gitignored. Everything sent is synthetic.

## Things that bit us

- The webhook sink is on a private address and Formbricks refuses that by default:
  `DANGEROUSLY_ALLOW_WEBHOOK_INTERNAL_URLS=1` is set here, never anywhere near production.
- Formbricks generates the webhook signing secret itself and ignores one you supply.
- Block ids must be cuid2-shaped; element ids may be any string.
- Hidden fields go inside `data`, not in a top-level `hiddenFields` key (that key is ignored).
