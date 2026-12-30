#!/bin/bash
# Runs once, on the first start with an empty data directory (docker-entrypoint-initdb.d), as the
# Postgres superuser. Creates a role + database for each service that keeps its own metadata, and the
# warehouse database. Schemas, application roles and grants for the warehouse come from Alembic (task 4).
# To change anything here on an existing install: `make reset` (wipes the volume) or write a migration.
set -euo pipefail

psql_admin() {
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" "$@"
}

# One role + database per service. The role owns its database; nobody else can connect to it.
create_service_db() {
  local name="$1" password
  password="$(cat "/run/secrets/${name}_db_password")"
  psql_admin --dbname postgres -v role="$name" -v pw="$password" <<'SQL'
create role :"role" login password :'pw';
create database :"role" owner :"role";
revoke all on database :"role" from public;
SQL
}

create_service_db dagster
create_service_db superset

# Warehouse: raw, privacy, meta, audit, staging ... core, marts live here (ADR 0002).
psql_admin --dbname postgres <<'SQL'
create database warehouse;
revoke all on database warehouse from public;
SQL
psql_admin --dbname warehouse <<'SQL'
revoke create on schema public from public;
create extension if not exists pg_stat_statements;
SQL
