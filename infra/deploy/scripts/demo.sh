#!/usr/bin/env bash
# `make demo`: the stack plus 90 days of synthetic responses, so the dashboards have something to show.
# All data is synthetic. DEMO_URL overrides the webhook URL (if hooks.localhost does not resolve).
set -euo pipefail
cd "$(dirname "$0")/../../.."
compose=${COMPOSE:-docker compose}
url=${DEMO_URL:-http://hooks.localhost:${CADDY_HTTP_PORT:-8080}/hooks/formbricks_main}
started=$(date +%s)

make up
echo "demo: sending 900 synthetic responses spread over the last 90 days"
uv run survey-generator --count 900 --rate 40 --seed 90 --defects screener --defects quality \
  --span-days 90 --start "$(date -u -d '90 days ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-90d +%Y-%m-%dT%H:%M:%SZ)" \
  --url "$url"
echo "demo: transforming"
$compose exec -T dagster-code with-secrets.sh dagster job execute -m orchestration.definitions -j transform_15min >/dev/null 2>&1
$compose exec -T dagster-code with-secrets.sh dagster job execute -m orchestration.definitions -j monitor >/dev/null 2>&1
echo "demo ready after $(($(date +%s) - started)) s"
echo "  dashboards  http://superset.localhost:${CADDY_HTTP_PORT:-8080}/superset/dashboard/product-scores/  (admin / secrets/superset_admin_password)"
echo "  runs        http://dagster.localhost:${CADDY_HTTP_PORT:-8080}/   (admin / secrets/caddy_basic_auth_password)"
echo "  health      http://health.localhost:${CADDY_HTTP_PORT:-8080}/    (same login)"
echo "send a few live responses: uv run survey-generator --count 20 --rate 5 --url $url"
