#!/usr/bin/env bash
# End-to-end idempotency check against the RUNNING stack (`make up` first): the generator sends 1,000
# distinct events plus 15% repeats through Caddy, the receiver container is restarted mid-run, and the
# number of new rows in raw.response_event must equal the number of distinct events: nothing lost to
# the outage, nothing counted twice. A fresh seed each run gives fresh event ids.
set -euo pipefail
cd "$(dirname "$0")/../../.."

SEED="${SEED:-$(date +%s)}"
URL="${URL:-http://hooks.localhost:8080/hooks/formbricks_main}"
RATE="${RATE:-40}"           # below the receiver's 50 requests/s limit per source
RESTART_AFTER="${RESTART_AFTER:-8}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

psql_count() {
  docker compose exec -T -e PGPASSWORD="$(cat secrets/postgres_superuser)" postgres \
    psql -h 127.0.0.1 -U postgres -d warehouse -tA -c "select count(*) from raw.response_event"
}

before="$(psql_count)"
echo "rows before: $before, seed: $SEED"

uv run survey-generator --count 250 --seed "$SEED" --duplicates 0.15 --rate "$RATE" --retries 15 \
  --url "$URL" --truth "$work/truth.jsonl" >"$work/generator.out" 2>"$work/generator.err" &
generator=$!

sleep "$RESTART_AFTER"
echo "restarting the receiver container mid-run..."
docker compose restart receiver >/dev/null

status=0
wait "$generator" || status=$?
cat "$work/generator.out"
[[ -s "$work/generator.err" ]] && head -5 "$work/generator.err"

after="$(psql_count)"
expected="$(python3 -c "
import json, sys
print(sum(len(json.loads(l)['event_ids']) for l in open(sys.argv[1])))" "$work/truth.jsonl")"
added=$((after - before))
echo "new rows: $added, expected distinct events: $expected, generator exit: $status"

if [[ "$status" -eq 0 && "$added" -eq "$expected" ]]; then
  echo "PASS: no loss, no duplicates"
else
  echo "FAIL" >&2
  exit 1
fi
