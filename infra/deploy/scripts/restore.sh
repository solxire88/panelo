#!/usr/bin/env bash
# Restore the three databases from one backup directory, then re-apply newer erasures (brief 9.3).
#
#   restore.sh backups/<timestamp> [ledger-directory]
#
# Run on a stack that has been started once with the SAME secrets/ (`make up` creates the roles). The second
# argument is a newer backup whose erasure ledger is replayed; default: the backup being restored.
# Decrypt *.age files first (age -d -i key.txt -o file file.age).
set -euo pipefail
source_dir=$(realpath "$1")
ledger_dir=$(realpath "${2:-$1}")
cd "$(dirname "$0")/../../.."
compose=${COMPOSE:-docker compose}
for db in warehouse dagster superset; do
  [[ -s "$source_dir/$db.dump" ]] || { echo "restore: $source_dir/$db.dump is missing" >&2; exit 1; }
done

# nothing may write while the databases are replaced
$compose stop caddy receiver health-app dagster-daemon dagster-webserver dagster-code superset
for db in warehouse dagster superset; do
  $compose exec -T postgres pg_restore -U postgres -d "$db" --clean --if-exists --exit-on-error <"$source_dir/$db.dump"
done

# Erasures filed after the restored backup are put back as open requests; the erasure sensor runs them.
{
  echo "create temp table r (like privacy.erasure_request);"
  echo "create temp table s (like privacy.suppression);"
  echo "copy r from stdin with (format csv, header);"
  cat "$ledger_dir/erasure_request.csv"
  echo '\.'
  echo "copy s from stdin with (format csv, header);"
  cat "$ledger_dir/suppression.csv"
  echo '\.'
  cat <<'SQL'
insert into privacy.erasure_request (request_id, identifier_type, identifier_hmac, key_version, mode,
    requested_at, due_at, status)
  select request_id, identifier_type, identifier_hmac, key_version, mode, requested_at, due_at, 'received'
  from r where request_id not in (select request_id from privacy.erasure_request);
insert into privacy.suppression select * from s on conflict (identifier_hmac) do nothing;
SQL
} | $compose exec -T postgres psql -U postgres -d warehouse -v ON_ERROR_STOP=1 -q

$compose up -d --wait --wait-timeout 300
echo "restored from $source_dir. Now: run the job 'reconcile', then 'make replay' to check the dbt tables."
