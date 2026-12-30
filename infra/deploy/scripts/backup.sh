#!/usr/bin/env bash
# Nightly backup (brief 9.3): the warehouse, Dagster and Superset databases, and the erasure ledger.
#
#   AGE_RECIPIENT   age public key; if set, every file is encrypted and the plain copy removed
#   RCLONE_REMOTE   rclone destination (e.g. s3:client-bucket/pipeline); if set, the backup is copied there
#   BACKUP_DIR      default backups/           KEEP_DAYS   default 35 (the erasure replay window)
#
# Without AGE_RECIPIENT the files hold pseudonymized personal data in clear: keep them on an encrypted disk.
# config/ is in git; secrets/ (with the HMAC key) must be backed up separately and encrypted.
set -euo pipefail
cd "$(dirname "$0")/../../.."
compose=${COMPOSE:-docker compose}
root=${BACKUP_DIR:-backups}
target="$root/$(date -u +%Y%m%dT%H%M%SZ)"
umask 077
mkdir -p "$target"

for db in warehouse dagster superset; do
  $compose exec -T postgres pg_dump -U postgres -Fc "$db" >"$target/$db.dump"
done
# the erasure ledger (request hashes, never identifiers), replayed after a restore of an older backup
for table in erasure_request suppression; do
  $compose exec -T postgres psql -U postgres -d warehouse -v ON_ERROR_STOP=1 \
    -c "copy privacy.$table to stdout with (format csv, header)" >"$target/$table.csv"
done

if [[ -n "${AGE_RECIPIENT:-}" ]]; then
  for file in "$target"/*; do
    age -r "$AGE_RECIPIENT" -o "$file.age" "$file"
    rm -- "$file"
  done
fi
if [[ -n "${RCLONE_REMOTE:-}" ]]; then
  rclone copy "$target" "$RCLONE_REMOTE/$(basename "$target")"
fi
# only directories this script names by timestamp are pruned
find "$root" -mindepth 1 -maxdepth 1 -type d -name '20??????T??????Z' -mtime +"${KEEP_DAYS:-35}" -exec rm -rf -- {} +
echo "backup written to $target"
