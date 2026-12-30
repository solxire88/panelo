#!/bin/sh
# Entrypoint wrapper: for every NAME_FILE=/path variable, export NAME with the file's content, then
# run the real command. Dagster and Superset read passwords from environment variables, but secrets
# must stay in files (not in the Compose file or in `docker inspect` output), so this bridges them.
set -eu

for entry in $(env | grep -E '^[A-Z0-9_]+_FILE=' || true); do
  name="${entry%%=*}"
  path="${entry#*=}"
  var="${name%_FILE}"
  if [ ! -r "$path" ]; then
    echo "with-secrets: cannot read $path (needed for $var)" >&2
    exit 1
  fi
  export "$var=$(cat "$path")"
done

exec "$@"
