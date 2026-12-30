-- Grants for the three application roles that exist at the baseline (ADR 0002).
--
-- Applied by migration 0001, after the roles (created in Python, because their passwords come from
-- secret files) and the schemas and tables exist. Plain SQL with no placeholders, so keep percent
-- signs and colons out of it. Once 0001 has shipped, a grant change is a NEW migration; update the
-- role table in docs/adr/0002 in the same pull request.
--
--   ingest_rw    insert only (receiver, pull assets). No select, so the receiver uses
--                INSERT ... ON CONFLICT DO NOTHING without RETURNING.
--   transform_rw reads raw, privacy and meta; owns the dbt schemas; writes the run log in meta.
--   bi_ro        reads marts and nothing else (Superset).
--
-- privacy_admin, health_ro and backup arrive in the phases that need them.

-- Nobody gets the public schema by accident, and no schema is open to PUBLIC.
revoke create on schema public from public;
revoke all on schema raw, privacy, meta, audit from public;

-- ---------------------------------------------------------------- ingest_rw
grant usage on schema raw, meta to ingest_rw;
grant insert on raw.response_event, raw.ingest_batch, meta.ingest_rejection to ingest_rw;
-- Pull batches set finished_at and status when they end. Update on this one table only.
grant update on raw.ingest_batch to ingest_rw;

-- ---------------------------------------------------------------- transform_rw
grant usage on schema raw, privacy, meta to transform_rw;
grant select on all tables in schema raw, privacy, meta to transform_rw;
-- The run log and the other meta tables are written by the pipeline itself.
grant insert, update on all tables in schema meta to transform_rw;
-- Tables added to these schemas by later migrations (run by the owner of this database).
alter default privileges in schema raw, privacy, meta grant select on tables to transform_rw;
alter default privileges in schema meta grant insert, update on tables to transform_rw;

-- ---------------------------------------------------------------- bi_ro
grant usage on schema marts to bi_ro;
grant select on all tables in schema marts to bi_ro;
-- dbt runs as transform_rw and creates the marts tables, so tables it creates must be readable.
alter default privileges for role transform_rw in schema marts grant select on tables to bi_ro;
-- Same for tables created by the migration owner (hand-made views, tests).
alter default privileges in schema marts grant select on tables to bi_ro;
