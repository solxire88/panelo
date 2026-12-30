# Survey Feedback Pipeline — Project Brief

Nov 22, 2026 · @fayfay

This brief fixes the scope, stack, data model and build plan for a single-tenant, config-driven survey feedback pipeline. At 10 hours a week, a portfolio-ready MVP (P1–P3) lands in about 20 weeks and the full scope (P1–P6) in about 34 weeks.

**Revision 1 (2026-11-23).** Review fixes: 5-minute transform cadence and corrected freshness math (2.2); C5 wording aligned with 3.2; per-page commits for pulls (C10); local-timezone config dates (3, 3.3, 3.7); small-cell suppression moved after aggregation and wide marts restricted (3.6); previous-config source for validation rules 6 and 8 (5.3); Google Forms response and event ids (8.1); `ingest_rw` without `RETURNING` (8.2); erasure and transform mutual exclusion (8.5, 7.1).

**Revision 2 (2026-11-23).** New demo scenario: Halden Research, a fictional Paris market research agency running product tests on fictional cigarette brands with adult smokers from online panels in France and Belgium. Research metrics (liking, purchase intent, attributes, JAR penalty, incidence) replace the NPS and campaign story; campaign and UTM attribution removed (Loi Évin); age and consent gate `screen_and_pseudonymize` (3.8, SC13, SC14); responses treated as possible health data (art. 9); panelist identity replaces email and order id; new config blocks; roadmap 339 h.

> **Fiction notice.** Every agency, brand, manufacturer, respondent and result in this brief is fictional, and all demo data is synthetic. The demo measures products for research, never for advertising or promotion.

## 0. Baseline assumptions

The prompt left capacity as "\[adjust: \~X hours/week\]". Every estimate below uses the values in this table. Change a value and rescale the estimates.

| Assumption | Value used in this brief | Revisit if |
| --- | --- | --- |
| Weekly capacity | 10 focused hours/week (part-time, alongside studies and a weekend job) | You can give more than 15 h/week, or less than 6 |
| Estimates | Focused hours, including tests and docs; each phase carries a 20% buffer | A phase overruns its estimate by more than 30% |
| Fictional client | "Halden Research": a Paris market research agency running product tests on fictional cigarette brands (e.g. "Norvane", made by the fictional "Ardent Tobacco Co.") with adult smokers recruited from online panels in France and Belgium. All data synthetic | A real client gives you their own context |
| Scale per client | Up to 50k responses/month, about 2M answer rows/year | A client exceeds 200k responses/month |
| Dev machine | 16 GB RAM laptop; the full stack uses about 7 GB at peak (nightly NLP) | Under 16 GB: run Superset and Dagster on a remote VM |
| Hosting | Docker Compose on one Linux VM. Free option for the public demo: Oracle Cloud Always Free Ampere VM (4 OCPU, 24 GB) | The free VM gets reclaimed or the client mandates a cloud |
| Languages | French and English in data (French-language panels in France and Belgium, English for the Brussels international sample), English in code and docs | A client needs another language, e.g. Dutch for Flanders (spaCy model + theme seeds) |
| Legal context | EU, GDPR. Smoking habits are treated as possible health data (art. 9). Tobacco advertising is banned in France (Loi Évin) and in Belgium, so the demo holds no campaign or attribution data. The developer is not a lawyer; the client's DPO decides lawful basis and retention | Always confirm with each client |

Wording used below: **MUST** = required for the phase to pass; **SHOULD** = expected unless an ADR says otherwise; **Decision** = a choice this brief makes; **Challenge** = a weak point in the original plan and its fix.

## 1. Executive summary, goals, non-goals, success criteria

The product is an open-source pipeline that turns survey responses from Formbricks, LimeSurvey, Google Forms and CSV/Excel files into clean, pseudonymized, analysis-ready data in Superset within 15 minutes. It is deployed once per company from one repository, and a new survey is onboarded by writing one YAML file.

The first use case is product testing for Halden Research: blind-coded cigarette products (fictional brands) tested monadically by adult smokers from online panels. Research analysts get overall liking, purchase intent, attribute ratings and JAR penalty analysis by study, product and sample source; incidence, field disposition and quota progress; question drop-off; response-quality flags; and free-text themes. Operators get a read-only health app that shows whether the data can be trusted right now.

### Goals

1. **G1 Reliable capture.** No submitted response is lost or double-counted, even with retries, restarts and duplicate webhooks.
2. **G2 Trustworthy numbers.** Every metric is computed on validated data. Bad rows are quarantined with a reason, never silently dropped.
3. **G3 Privacy by design.** No direct identifier reaches the analytics layers. Under-18 and no-consent responses are deleted before any transform and survive only as daily counts. Erasure propagates through every layer and is provable.
4. **G4 Survives change.** Renamed, added and removed questions keep dashboards continuous.
5. **G5 Config, not code.** Onboarding a survey needs a YAML file and a secret, no Python or SQL.
6. **G6 Sellable.** One-command demo, documented operations, and a case study a client can read in 10 minutes.

### Non-goals

- No form builder, no survey hosting. The pipeline only reads from existing tools.
- No multi-tenancy. One deployment, one database, one company.
- No streaming (Kafka, Flink) and no sub-minute dashboards. The freshness target is 15 minutes.
- No model training. Only pretrained open-source NLP models, run on CPU.
- No closed or paid APIs (no OpenAI, no hosted LLMs) in the data path.
- No write-back to the panel provider or the survey tools. No contacting, re-targeting or profiling of respondents from pipeline data; the panel profile is used for analysis only.
- No advertising, promotion or attribution use. The demo measures products for research and holds no campaign, UTM or media data (Loi Évin).
- No panel management: recruitment, incentives and quota sourcing stay with the panel provider.
- No admin UI. The health app is read-only and does not install or manage other tools.
- No Kubernetes, no managed cloud services. Docker Compose on one VM.
- No legal advice. The pipeline provides mechanisms (retention, erasure, audit); the client decides policy.

### Success criteria

Each criterion is measured by an automated test or a recorded check in the repo, mostly on the synthetic dataset.

| ID | Criterion | Target | Measured by |
| --- | --- | --- | --- |
| SC1 | End-to-end freshness (submission to mart row) | p95 ≤ 15 min over a 24 h synthetic load (1 response every 10 s) | `meta.pipeline_run` + `meta.source_health` timestamps |
| SC2 | Receiver latency | p99 < 300 ms at 20 requests/s on the dev laptop | Locust load test in CI-nightly |
| SC3 | No loss, no double count | 10,000 events with 15% duplicates and 2 receiver restarts give exactly the expected response count | E2E test `test_no_loss_no_dupes` |
| SC4 | Idempotent replay | Rebuilding all layers from raw yields identical row counts and per-table checksums | Replay test `test_full_replay_is_deterministic` |
| SC5 | Defect detection | Recall ≥ 0.90 and precision ≥ 0.90 for bot, speeder, straightliner and duplicate flags against generator ground truth | `tests/e2e/test_quality_flags.py` |
| SC6 | No silent drop | Every raw event ends in exactly one of: accepted, superseded, quarantined, suppressed. Events purged by the age and consent gate leave raw and are counted in `meta.purged_response_count` | dbt test `raw_events_fully_accounted` + purge-count check |
| SC7 | Config-only onboarding | A second study (a LimeSurvey in-home use test) onboarded with zero changes outside `config/` and `.env`, in ≤ 2 h | P3 acceptance demo, recorded |
| SC8 | Schema change continuity | A question renamed mid-field keeps the product-scores dashboard gap-free after a YAML change | E2E test on the synthetic "rename" scenario |
| SC9 | No direct identifiers downstream | 0 emails, phone numbers, IBANs or plaintext panelist ids found in `core` and `marts` | PII scan test (regex + Presidio) on every CI run |
| SC10 | Erasure | One request purges a respondent from every layer in ≤ 60 min, verified by a 0-row check | `test_erasure_end_to_end` |
| SC11 | Silent source failure | A stopped webhook source raises an alert within 30 min | Health E2E test with the generator paused |
| SC12 | Demo | `make demo` on a clean 16 GB laptop shows seeded dashboards in ≤ 10 min | Timed run before each release |
| SC13 | Age gate | The generator injects 3% under-18 responses: after the next `screen_and_pseudonymize` run, 0 of them in any layer (raw, privacy, staging through marts), none ever visible to staging, each counted once in `meta.purged_response_count` with reason `underage` | E2E test `test_underage_purged_everywhere` |
| SC14 | Consent gate | The generator injects 3% refused-consent and 1% unanswered-consent responses: same checks; refused ones counted as `no_consent` at once, unanswered ones as `screener_incomplete` after 24 h | E2E test `test_no_consent_purged_everywhere` |

## 2. Architecture

One Postgres cluster holds raw, warehouse and metadata. A FastAPI receiver writes raw events, Dagster runs everything else, and Superset and the health app only read. Nothing in the analytics path calls a closed service.

### 2.1 Component diagram

![Component diagram: sources, edge, Postgres schemas, Dagster jobs and readers](figures/architecture.svg)

*Source of truth: [`figures/architecture.svg`](figures/architecture.svg), shown with notes in [`figures/architecture.html`](figures/architecture.html). Update the SVG whenever this section changes.*

Six containers form the core, plus a one-shot `migrate` container that applies the Alembic migrations before Dagster starts: `postgres`, `receiver`, `dagster-webserver`, `dagster-daemon`, `dagster-code` (assets, dbt, Soda, NLP), `superset`, plus `caddy` and later `health-app`. Dagster and Superset each get their own database in the same cluster for their internal metadata.

### 2.2 Data flow

1. A respondent submits. Formbricks or the Apps Script trigger POSTs to `https://<host>/hooks/<source_instance>`.
2. The receiver verifies the signature and timestamp, caps the body at 512 KB, computes `dedupe_key`, and runs `INSERT … ON CONFLICT (dedupe_key) DO NOTHING` into `raw.response_event`. It answers `202` in under 300 ms. It does no parsing beyond the envelope.
3. LimeSurvey has no outbound webhook in core, so a Dagster asset pulls new responses every 5 minutes. Google Forms and Formbricks also get a daily reconciliation pull that backfills anything the webhooks missed.
4. The sensor ticks every 60 seconds and applies the debounce rule below. When it fires, one run executes: `screen_and_pseudonymize` (age and consent gate: delete under-18 and no-consent responses from raw and add them to `meta.purged_response_count`; then HMAC of identity fields, banding, suppression check; see 3.8) → `redact_free_text` (Presidio) → `dbt build --select tag:fifteen_min` → Soda contracts → `record_pipeline_run`. Staging reads only events the gate has passed, so nothing unscreened reaches a transform.
5. Superset reads `marts` only, with a 5-minute cache. The health app reads `meta`, `quarantine` counts and `privacy` status tables only.
6. Nightly at 02:30 Europe/Paris: NLP enrichment, quality rescoring, a full `dbt build` as a drift check, retention tokenization, backups.
7. Every 5 minutes: `compute_source_health` writes `meta.source_health`, then `evaluate_alerts` opens, re-notifies or resolves alerts.

**Debounce rule (Decision, revised).** The sensor launches a transform run when all of these hold: new rows exist after the cursor; no transform run is in progress (Dagster run queue limit 1 for the tag `transform`, shared with the `erasure` job, see 8.5); and either 5 minutes have passed since the last run started, or the backlog exceeds 2,000 events (then a 2-minute minimum gap applies). Worst case for one event: it arrives just after run N starts; run N+1 starts 5 minutes later (plus up to 60 s of sensor tick, or right after run N if N lasts longer) and finishes within the 4-minute run target (9.5). That is about 10 minutes to the mart row, 5 minutes of margin under SC1. Charts add the Superset cache (up to 5 minutes), so a dashboard can lag up to about 15 minutes; SC1 measures the mart row, not the chart. At 50k responses/month (about 1 per minute) a 5-minute cadence costs almost nothing.

### 2.3 Choices and the rejected alternative per layer

| Layer | Choice (pin) | Why it fits this project | Rejected alternative | Why rejected |
| --- | --- | --- | --- | --- |
| Ingestion | FastAPI + Pydantic v2, Uvicorn | Typed, async, auto OpenAPI; same language as Dagster | Airbyte | About 10 containers and several GB of RAM for 4 sources; weak at receiving webhooks |
| Pull connectors | Small Python clients inside Dagster assets | Only LimeSurvey and two reconciliation pulls; full control of cursors | dlt (data load tool) | Good library, but an extra abstraction for two endpoints. Revisit at 5+ pull sources |
| Storage | Postgres 17 | JSONB, roles, one engine for raw + warehouse, every client can operate it | DuckDB | Single writer; concurrent webhook writes and Superset reads are unsafe; no roles |
| Transform | dbt-core 1.11 (Python) + dbt-postgres 1.11 | Tests, docs, lineage, incremental models; the market signal clients and recruiters look for | SQLMesh | Strong engine, smaller ecosystem and lower client recognition |
| Orchestration | Dagster 1.12.x | Assets map 1:1 to dbt models; sensors, asset checks, freshness policies | Airflow | Task-centric, heavier, weaker dbt asset lineage |
| Data quality | dbt tests (gates) + Soda Core 4 contracts (boundary checks) | dbt tests sit next to models; Soda contracts give a readable, tool-neutral contract for core tables | Great Expectations | Verbose, heavy configuration for a solo developer |
| PII detection | Microsoft Presidio + spaCy FR/EN models | Built-in recognizers for emails, phones, IBAN, credit cards; NER for names; extensible | Regex only | Misses names and addresses inside free text |
| NLP | `lingua` language detection, multilingual sentence-transformers, XLM-R sentiment, CPU only | Deterministic, FR/EN, runs nightly on a small VM | Local LLM (Ollama) | 4–8 GB RAM, slow on CPU, non-deterministic outputs are hard to test |
| BI | Apache Superset 6.1.x | Apache 2.0, RBAC, SQL Lab, dashboard export/import as YAML | Metabase OSS | Serialization (dashboards as code) is a paid feature |
| Health app | FastAPI + Jinja2 + HTMX + Chart.js | Reuses the receiver stack, no JS build step, read-only by design | Streamlit | Hard to style as a product, weak auth, reruns whole script per interaction |
| Deployment | Docker Compose + Caddy | One VM, automatic HTTPS, one-command demo | Kubernetes + Helm | Operations overhead no single-tenant client of this size needs |
| Secrets | Docker secrets files + `sops`/`age` for client repos | No server to run; encrypted at rest in git | HashiCorp Vault | Extra service to operate; BSL license since 2023 |
| Migrations | Alembic with raw SQL (`op.execute`) for `raw`, `meta`, `privacy`, `audit` | Versioned DDL for tables dbt must not own | Let dbt create everything | dbt would drop and recreate tables that hold the only copy of raw events |

### 2.4 Challenges to the fixed decisions

These are the weak points found in the original plan and the fix this brief adopts.

| # | Original assumption | Problem | Decision |
| --- | --- | --- | --- |
| C1 | Raw payloads are immutable | Raw holds identifiers, free text and possibly responses from minors or without consent. The gate, erasure and retention must change it | Raw is immutable to the pipeline. Only three audited privacy jobs (age and consent gate, erasure, retention tokenization) may delete or rewrite rows, each logged in `audit.privacy_action` |
| C2 | Google Forms supports webhook ingestion | It has no webhook. The Forms API "watch" only notifies a Cloud Pub/Sub topic, carries no response data, and expires after a week ([Google docs](https://developers.google.com/forms/api/guides/push-notifications)) | Push with an installable Apps Script `onFormSubmit` trigger that sends a signed POST; reconcile nightly with `forms.responses.list` |
| C3 | Instant ingestion for all sources | LimeSurvey core has no outbound webhook | LimeSurvey is pulled every 5 min through RemoteControl 2 (`export_responses`). Its freshness target is 20 min, stated in docs |
| C4 | dbt tests + Soda form quality gates with a quarantine table | Tests report failures; they do not move rows | Quarantine is model logic: rules evaluated in SQL route rows. Tests then assert the accepted layer is clean |
| C5 | SCD2 `dim_question` | dbt snapshots keep state that cannot be rebuilt if lost, which breaks replay | Build SCD2 from config, not snapshots. Every validated config is appended to `meta.survey_config_version` (append-only history). `meta.question_version` is re-flattened from the latest config of each survey, which must carry the full dated history: `source_fields` ranges, `labels[]` and `effective_to` (validation rules 3, 7 and 8). No dbt snapshots |
| C6 | HMAC pseudonymization protects identities | Pseudonymized data is still personal data under GDPR | `core` and `marts` are treated as personal data: access control, retention and erasure apply to them too |
| C7 | Webhooks deliver everything | Webhook failures are silent (expired secret, deleted hook, network) | Volume-vs-baseline alerts plus daily reconciliation pulls that count and backfill |
| C8 | Alerting lives in the health web app | If the app is down, nothing alerts | Alert evaluation runs in Dagster. The app only displays. A heartbeat to an external dead-man switch catches a dead host |
| C9 | Pseudonymize anywhere | HMAC in dbt puts the key in compiled SQL and logs | HMAC runs only in a Python asset reading the key from a secret file |
| C10 | Incremental on an identity column | Rows committed out of order can be skipped forever | Incremental filter on `received_at` with a 15-minute overlap, plus idempotent `delete+insert` on deterministic keys. `received_at` is set at transaction start, so no insert transaction may outlive the overlap: pull and upload connectors commit per page (at most 500 rows, one transaction each) |
| C11 | Free-text themes via topic modelling | Unsupervised topics on a few hundred comments are unstable week to week | Fixed theme taxonomy (YAML seed phrases) classified by embedding similarity. BERTopic only as an optional exploratory report |
| C12 | Two quality tools | Double the configuration for one developer | Soda Core is scoped to contracts on `core` tables and is first on the cut list. Soda Core v4 moved to a contracts syntax in January 2026, so pin it ([release notes](https://docs.soda.io/release-notes/soda-core-release-notes)) |
| C13 | "Free-tier hosted" demo | The stack needs about 7 GB RAM; most free tiers give under 1 GB | Oracle Cloud Always Free Ampere is the only viable free host. Fallback: a recorded demo plus local `make demo` |
| C14 | Dagster as a stable long-term choice | Prefect announced the acquisition of Dagster Labs in July 2026; both say the open-source project, license and roadmap continue ([Dagster announcement](https://dagster.io/blog/prefect-is-acquiring-dagster)) | Keep Dagster. Keep business logic in plain Python packages and dbt, so orchestration code stays a thin layer |

### 2.5 Constraints specific to cigarette research

The demo subject is regulated. These constraints shape the design; the client's DPO and legal counsel confirm them for each deployment (this is not legal advice).

| Constraint | Where it comes from | What the pipeline does |
| --- | --- | --- |
| No tobacco advertising or promotion | Loi Évin (France, 1991) and later tobacco laws; Belgium has an equivalent ban | No campaign, UTM, channel or media data; no attribution marts; results framed as product research; dashboards carry a "research use only" footer |
| Respondents must be adults (18+) | Legal age for buying tobacco in France and Belgium; panel and research codes | Age band asked right after consent; `screen_and_pseudonymize` deletes under-18 responses from raw before any transform (SC13) |
| Smoking habits are possible health data | GDPR art. 9 | Explicit consent under art. 9(2)(a), asked first and enforced by the gate (SC14); DPIA template; minimum reporting base n = 30; `health_quitting` comments shown as counts only |
| Research stays separate from marketing | ICC/ESOMAR International Code on market and social research | Panel profile used for analysis only; no write-back, no contact lists, no respondent-level export to the end client |
| Plain packaging | French and Belgian plain-packaging rules | Products are blind-coded (e.g. `P417`); no pack-design or brand-imagery questions in the demo |
| The subject may put off some readers | Portfolio and sales context | Every brand fictional, all data synthetic; a neutral backup demo config (coffee product test) runs on the same code |

## 3. Data model

The model has seven Postgres schemas. Alembic owns `raw`, `privacy`, `meta` and `audit`, which hold state that cannot be recomputed. dbt owns `staging`, `intermediate`, `quarantine`, `core` and `marts`, which can always be rebuilt from raw plus config.

Two rules make replay deterministic. Keys are hashes of business identifiers (`md5(survey_key || '|' || source_response_id)`), never sequences. Timestamps are `timestamptz` in UTC; `_date` columns are dates in the deployment timezone (Europe/Paris for the demo).

**Config dates are local (Decision).** Every date in survey YAML (`from`, `until`, `effective_to`) and in `meta.question_version` and `meta.field_map` is a local date in `deployment.timezone`. Point-in-time joins compare `submitted_date` (`(submitted_at at time zone '<tz>')::date`) with the half-open range `[effective_from, effective_to)`, never the UTC date. A rename "on 1 February" therefore switches at 00:00 Paris time, not at 01:00.

| Schema | Owner | Holds | Readable by |
| --- | --- | --- | --- |
| `raw` | Alembic | Every received payload, as received, until the age and consent gate deletes failing responses (within one transform cycle) | `ingest_rw`, `transform_rw`, `privacy_admin` |
| `privacy` | Alembic | HMAC respondent keys, redacted text, erasure requests, suppression list | `transform_rw`, `privacy_admin`; status views for `health_ro` |
| `meta` | Alembic | Config history, run log, source health, test results, alerts, watermarks, daily purged-response counts | `transform_rw`, `health_ro` |
| `audit` | Alembic | Append-only log of privacy actions | `privacy_admin`, `health_ro` (aggregates only) |
| `staging`, `intermediate` | dbt | Parsed, typed, mapped records | `transform_rw` |
| `quarantine` | dbt | Rows failing blocking rules, with reasons | `transform_rw`, `health_ro` |
| `core`, `marts` | dbt | Facts, dimensions, BI tables | `transform_rw`; `bi_ro` reads `marts` only |

### 3.1 Raw layer (Alembic)

```sql
create table raw.ingest_batch (
  batch_id        uuid primary key,
  source_system   text not null,
  source_instance text not null,
  channel         text not null check (channel in ('pull','upload','replay')),
  started_at      timestamptz not null default now(),
  finished_at     timestamptz,
  cursor_from     text,
  cursor_to       text,
  rows_received   int,
  rows_inserted   int,
  status          text not null check (status in ('running','succeeded','failed')),
  error           text
);

create table raw.response_event (
  event_id           bigint generated always as identity primary key,
  source_system      text not null check (source_system in ('formbricks','limesurvey','google_forms','file')),
  source_instance    text not null,                -- e.g. 'formbricks_main'
  ingest_channel     text not null check (ingest_channel in ('webhook','pull','upload','replay')),
  source_survey_id   text not null,
  source_response_id text,                         -- null only if the envelope cannot be parsed
  source_event_id    text,                         -- webhook-id header, or synthetic id for pulls
  event_type         text not null,                -- responseCreated | responseUpdated | responseFinished | pulled_row | file_row
  dedupe_key         text not null unique,         -- source_system:source_instance:coalesce(source_event_id, sha256 hex)
  received_at        timestamptz not null default now(),
  source_event_at    timestamptz,                  -- timestamp claimed by the source
  payload            jsonb not null,
  payload_sha256     bytea not null,
  http_headers       jsonb not null default '{}',  -- allowlisted headers only
  signature_status   text not null check (signature_status in ('valid','not_applicable')),
  batch_id           uuid references raw.ingest_batch(batch_id),
  pii_state          text not null default 'plaintext' check (pii_state in ('plaintext','tokenized')),
  pii_tokenized_at   timestamptz,
  screen_state       text not null default 'pending' check (screen_state in ('pending','passed','not_regulated'))  -- set by the gate (3.8)
);
create index response_event_received_brin on raw.response_event using brin (received_at);
create index response_event_response_idx on raw.response_event (source_system, source_survey_id, source_response_id);
create index response_event_pending_idx on raw.response_event (received_at) where screen_state = 'pending';

create table raw.form_definition (
  definition_id     bigint generated always as identity primary key,
  source_system     text not null,
  source_instance   text not null,
  source_survey_id  text not null,
  fetched_at        timestamptz not null default now(),
  definition        jsonb not null,
  definition_sha256 bytea not null,
  unique (source_system, source_instance, source_survey_id, definition_sha256)
);

create table raw.panel_profile_pseudo (           -- panel-profile import; panelist_id hashed in Python before insert
  panelist_key   text not null,                   -- HMAC of normalized panelist_id
  key_version    smallint not null,
  panel_source   text not null,                   -- e.g. 'panel_fr_a'
  age_band       text,                            -- a band, never a birth date
  region         text,                            -- FR region or BE province
  smoker_type    text,                            -- daily | occasional | former | never
  batch_id       uuid not null references raw.ingest_batch(batch_id),
  primary key (panelist_key, batch_id)
);
-- Analysis only: never used to contact, re-target or profile respondents.
```

Requests that fail signature checks never reach `raw`. They are counted in `meta.ingest_rejection` (time, path, reason, body SHA-256, body size), so the health app can show them without storing attacker-controlled bodies. No partitioning until `raw.response_event` passes 10M rows; then partition by month on `received_at`.

### 3.2 Privacy, meta and audit (Alembic)

```sql
create table privacy.hmac_key_registry (
  key_version  smallint primary key,
  fingerprint  text not null,          -- first 8 hex chars of sha256(key); never the key
  created_at   timestamptz not null default now(),
  retired_at   timestamptz
);

create table privacy.event_respondent (
  event_id        bigint primary key references raw.response_event(event_id) on delete cascade,
  respondent_key  text not null,       -- hex HMAC-SHA256 of the normalized identity value
  identity_basis  text not null check (identity_basis in ('panelist_id','anonymous')),
  key_version     smallint not null references privacy.hmac_key_registry(key_version),
  created_at      timestamptz not null default now()
);

create table privacy.text_redaction (
  event_id         bigint not null references raw.response_event(event_id) on delete cascade,
  source_field_id  text not null,
  language         text,               -- 'fr' | 'en' | null
  redacted_text    text not null,      -- entities replaced by <EMAIL>, <PHONE>, <PERSON> ...
  entity_counts    jsonb not null,     -- {"EMAIL_ADDRESS": 1, "PERSON": 2}
  analyzer_version text not null,
  redacted_at      timestamptz not null default now(),
  primary key (event_id, source_field_id)
);

create table privacy.erasure_request (
  request_id      uuid primary key,
  identifier_type text not null check (identifier_type in ('panelist_id')),  -- requests arrive through the panel provider
  identifier_hmac text not null,       -- computed at intake; plaintext never stored
  key_version     smallint not null,
  mode            text not null default 'delete' check (mode in ('delete','anonymize')),
  requested_at    timestamptz not null default now(),
  due_at          timestamptz not null,                 -- requested_at + 30 days
  status          text not null check (status in ('received','in_progress','completed','failed','no_match')),
  rows_affected   jsonb,               -- {"raw.response_event": 3, "core.fact_answer": 27, ...}
  completed_at    timestamptz,
  verified_at     timestamptz          -- set when the 0-row verification query passes
);

create table privacy.suppression (
  identifier_hmac text primary key,
  key_version     smallint not null,
  request_id      uuid references privacy.erasure_request(request_id),
  added_at        timestamptz not null default now()
);

create table meta.survey_config_version (
  config_version_id bigint generated always as identity primary key,
  survey_key        text not null,
  config_sha256     text not null,
  config            jsonb not null,    -- validated YAML as JSON
  git_commit        text,
  loaded_at         timestamptz not null default now(),
  unique (survey_key, config_sha256)
);

-- Flattened from the latest config of each survey on every load (truncate + insert in one transaction).
-- Derived, not a log: the latest config carries the full dated history (C5).
create table meta.question_version (
  survey_key text, question_key text, version_no int, effective_from date, effective_to date,
  question_type text, metric text, scale_key text, attribute text, position int, is_conditional boolean,
  label_en text, label_fr text, comparability_group text,
  primary key (survey_key, question_key, version_no)
);
create table meta.field_map (
  survey_key text, source_survey_id text, source_field_id text, question_key text,
  role text check (role in ('answer','hidden','pii','ignore')),
  effective_from date, effective_to date,
  primary key (survey_key, source_survey_id, source_field_id, effective_from)
);
create table meta.scale_label_map (
  scale_key text, label_normalized text, value numeric,
  primary key (scale_key, label_normalized)
);

create table meta.pipeline_run (
  run_id            text primary key,  -- Dagster run id
  job_name          text not null,     -- transform_15min | nightly | erasure | pull_limesurvey ...
  trigger           text not null,     -- sensor | schedule | manual | backfill
  status            text not null,     -- started | succeeded | failed | canceled
  started_at        timestamptz not null,
  finished_at       timestamptz,
  events_in         int,
  responses_upserted int,
  rows_quarantined  int,
  max_received_at   timestamptz,       -- newest raw event this run covered
  error_class       text,
  error_message     text,              -- truncated to 2,000 chars, no payload content
  git_sha           text
);

create table meta.source_health (
  checked_at          timestamptz not null,
  source_instance     text not null,
  survey_key          text not null,
  last_event_at       timestamptz,
  events_last_hour    int not null,
  expected_last_hour  numeric,         -- median of same hour-of-week over the last 4 weeks
  freshness_minutes   numeric,         -- now - newest mart row covering this survey
  status              text not null check (status in ('ok','warn','critical','no_baseline')),
  reasons             text[] not null default '{}',
  primary key (checked_at, source_instance, survey_key)
);

create table meta.quality_check_result (
  run_id      text not null,
  tool        text not null check (tool in ('dbt','soda')),
  check_name  text not null,
  object_name text not null,
  severity    text not null check (severity in ('error','warn')),
  status      text not null check (status in ('pass','fail','error','skipped')),
  failures    bigint,
  executed_at timestamptz not null,
  primary key (run_id, tool, check_name)
);

create table meta.alert_event (
  alert_id         bigint generated always as identity primary key,
  rule_key         text not null,      -- freshness_breach | volume_drop | test_failure | quarantine_spike | erasure_overdue | run_failed
  scope            text not null,      -- e.g. 'formbricks_main/cig_product_test_q1'
  severity         text not null check (severity in ('warn','critical')),
  opened_at        timestamptz not null,
  last_notified_at timestamptz,
  resolved_at      timestamptz,
  message          text not null       -- counts and names only, never respondent data
);
create unique index alert_open_once on meta.alert_event (rule_key, scope) where resolved_at is null;

create table meta.ingest_rejection (
  rejected_at timestamptz not null default now(), path text, reason text,
  body_sha256 bytea, body_bytes int
);

create table meta.purged_response_count (    -- the only trace of responses deleted by the age and consent gate
  purge_date date not null,                  -- local date in deployment.timezone
  survey_key text not null,                  -- 'unknown' for unmapped surveys purged after 7 days
  reason     text not null check (reason in ('underage','no_consent','screener_incomplete')),
  responses  int  not null check (responses >= 0),
  primary key (purge_date, survey_key, reason)
);

create table audit.privacy_action (
  action_id     bigint generated always as identity primary key,
  action_type   text not null check (action_type in ('screen_purge','erasure','retention_tokenize','retention_delete','key_rotation','restore_replay')),
  actor         text not null,         -- dagster job name or operator login
  target        jsonb not null,        -- request_id, survey_key, date range; never plaintext identifiers
  rows_affected jsonb,
  started_at    timestamptz not null,
  finished_at   timestamptz,
  run_id        text
);
-- A trigger raises an exception on UPDATE or DELETE of audit.privacy_action.
```

### 3.3 Staging and intermediate (dbt)

| Model | Grain | Materialization | Purpose |
| --- | --- | --- | --- |
| `stg_formbricks__events` | 1 raw event | incremental, `delete+insert` on `event_id` | Parse envelope: response id, `finished`, timestamps, hidden fields, `data` object |
| `stg_limesurvey__events` | 1 raw event | incremental | Same envelope from the RemoteControl export row |
| `stg_google_forms__events` | 1 raw event | incremental | Same envelope from the Apps Script payload (format defined by us) |
| `stg_file__events` | 1 raw event | incremental | One uploaded row = one event |
| `stg_events` | 1 raw event | incremental | Union of the four, joined to `meta.field_map` to resolve `survey_key`; only events with `screen_state` `passed` or `not_regulated`; PII fields removed |
| `stg_answers_long` | event × source field | incremental | `jsonb_each` of answers; `raw_value jsonb`, `raw_value_text` |
| `int_response_versions` | 1 event | incremental | Ranks events per response by `source_event_at`, `received_at`, `event_id` |
| `int_response_latest` | 1 response | table | Latest version per `(survey_key, source_response_id)` |
| `int_answers_mapped` | response × question × option | incremental | Field → `question_key` valid on the local `submitted_date`; label → value via `scale_label_map`; `parse_status` |
| `int_rule_evaluations` | record × rule | incremental | One row per failed rule, with severity |
| `int_quality_signals` | 1 response | table | Duration, straightline count, honeypot, duplicate group, text gibberish score |
| `int_response_screening` | 1 response | table | Smoker type, `is_qualified` (answer in `screener.qualifying_values`), quota cell, termination reason; feeds incidence and disposition |
| `int_event_outcome` | 1 raw event | table | Exactly one of `accepted`, `superseded`, `quarantined`, `suppressed` |

Incremental filter used by every incremental model on raw (C10):

```sql
{% if is_incremental() %}
where received_at > (select coalesce(max(received_at), '1970-01-01') - interval '15 minutes' from {{ this }})
{% endif %}
```

### 3.4 Quarantine (dbt)

`quarantine.rejected_records` is derived state: the set of records that currently fail a blocking rule. Fix the config or the source and the next run drops the row from quarantine and accepts it. A post-run Dagster step appends new and cleared rejections to `quarantine.rejection_history`, so nothing disappears without a trace.

Columns: `rejection_key` (md5 of event, field, rule), `event_id`, `survey_key`, `grain` (`response` | `answer`), `source_field_id`, `rule_code`, `severity` (`block` | `warn`), `detail jsonb`, `first_detected_at`, `last_detected_at`.

| Rule | Code | Grain | Severity | Effect |
| --- | --- | --- | --- | --- |
| Survey id not in any config | `R001_unknown_survey` | response | block | Response held until a YAML maps it |
| Payload cannot be parsed | `R002_unparseable` | response | block | Held; raw kept for replay |
| Response id missing | `R003_no_response_id` | response | block | Held |
| Field not in config | `R010_unmapped_field` | answer | warn | Response accepted; field ignored; shown in health app as schema drift |
| Numeric value outside the scale | `R011_out_of_scale` | answer | block | Answer excluded, response kept |
| Text label not in the scale's label map | `R012_unmapped_label` | answer | block | Answer excluded until the map is extended |
| Type mismatch (text in a numeric field) | `R013_type_mismatch` | answer | block | Answer excluded |
| Submitted more than 10 min in the future | `R020_future_timestamp` | response | block | Held |
| Submitted before the survey's first config date | `R021_before_survey_start` | response | warn | Accepted, flagged |
| Submitted outside the study's field dates | `R022_outside_field_dates` | response | warn | Accepted, flagged; excluded from field-disposition totals |
| Product code not in `study.products` | `R023_unknown_product` | response | block | Held until the YAML lists the product |

### 3.5 Core (dbt)

| Model | Grain | Key | Notes |
| --- | --- | --- | --- |
| `dim_survey` | survey | `survey_key` | Name, source system, owner, status, current config sha |
| `dim_question` | question version | `question_version_key` | SCD2 from `meta.question_version`: `valid_from`, `valid_to` (exclusive, `9999-12-31` when current), `is_current` |
| `dim_respondent` | respondent | `respondent_key` | HMAC key, `identity_basis`, `is_anonymous`, `first_seen_at`, `last_seen_at`, `panelist_key` (same HMAC as the panel-profile import) |
| `dim_panelist` | panelist | `panelist_key` | Latest panel-profile import: age band, region, smoker type, panel source. Analysis only, never contact or targeting |
| `dim_study` | study | `study_key` | From the `study` config block: fictional client, category, methodology, field start and end, target completes |
| `dim_product` | product in a study | `product_key` | Blind code (e.g. `P417`), fictional brand, variant, `is_benchmark` |
| `dim_sample_source` | panel source | `sample_source_key` | Panel provider label, country |
| `dim_date` | day | `date_day` | Generated with `dbt_utils.date_spine` |
| `fact_response` | latest version of a response | `response_key` | See columns below |
| `fact_answer` | response × question × option | `answer_key` | Only answered values; missingness is derived, not stored |
| `fact_answer_text` | response × free-text question | `answer_key` | Redacted text from `privacy.text_redaction` + nightly sentiment and themes |

```text
fact_response
  response_key, survey_key, study_key, source_system, source_response_id, respondent_key, is_anonymous,
  panelist_key, product_key, sample_source_key, quota_cell, smoker_type, is_qualified, termination_reason,
  submitted_at, submitted_date, started_at, duration_seconds, is_finished, last_answered_position,
  answered_count, language, device_type, event_count, first_received_at, last_received_at,
  quality_flags text[], quality_score numeric, quality_version int, is_reportable boolean, config_sha256

fact_answer
  answer_key, response_key, survey_key, question_key, question_version_key, option_key,
  respondent_key, product_key, attribute, submitted_at, submitted_date,
  value_numeric, value_normalized (0–1 within the scale), value_bool, value_label,
  jar_group ('too_little' | 'just_right' | 'too_much', jar questions only),
  parse_rule ('numeric_cast' | 'label_map:<scale_key>' | 'choice'), is_reportable

fact_answer_text
  answer_key, response_key, survey_key, question_key, product_key, language, redacted_text, char_length,
  sentiment_label ('negative'|'neutral'|'positive'), sentiment_score, themes text[], primary_theme,
  is_counts_only boolean (a theme in nlp.counts_only_themes matched, or not yet classified),
  model_versions jsonb, enriched_at
```

Quality flags on `fact_response`:

| Flag | Rule (defaults, overridable per survey) | Counted in metrics by default |
| --- | --- | --- |
| `bot_honeypot` | Hidden honeypot field is not empty | No |
| `bot_speed` | Under 5 s total with 3 or more answers | No |
| `speeder` | Duration under 0.33 × rolling 30-day median for the survey (needs n ≥ 50; else under 20 s) | No |
| `straightliner` | Same value on 4 or more Likert items of one scale | Yes, flagged and filterable |
| `duplicate_superseded` | Same `respondent_key` completes the same study more than once; every complete after the first (a panelist tests a study once) | No |
| `duplicate_payload` | Identical answer hash from another response id within 10 min | No |
| `gibberish_text` | Free text over 20 characters with language confidence under 0.5 or 5+ repeated characters | Yes, flagged |
| `partial` | `is_finished = false` | Yes, for the questions it answered |

`is_reportable = not (quality_flags && excluded_flags)`, where `excluded_flags` comes from config. Nightly rescoring recomputes speeder thresholds for the last 30 days and bumps `quality_version`.

### 3.6 Marts (dbt)

| Model | Grain | Built how |
| --- | --- | --- |
| `mart_survey__<survey_key>` | 1 response | Macro `pivot_survey(survey_key)` reads `meta.question_version` at compile time and emits one column per current `question_key`. Dashboards bind to stable keys, so renames never break charts |
| `mart_product_scores` | study × product × sample source × quota cell | n; sums and sums of squares of overall liking and each attribute rating; purchase-intent top-2-box count and n. Superset computes means, standard deviations and top-2-box shares from these; never average means |
| `mart_jar_penalty` | study × product × JAR attribute | n and sum of overall liking in each JAR group (too little, just right, too much); shares, penalties and weighted penalties computed from these (definitions below) |
| `mart_field_disposition` | date × study × sample source | Screened, qualified, not qualified, over quota, partial, complete and quality-removed counts; purged counts by reason from `meta.purged_response_count`; incidence = qualified ÷ screened |
| `mart_quota_progress` | study × quota cell | Target from `study.quotas`, reportable completes, share of target, completes in the last 24 h |
| `mart_question_dropoff` | week × survey × question | Reached, answered, dropped here, drop rate; conditional questions excluded from denominators |
| `mart_response_quality_daily` | date × survey × source | Totals and rates per flag, quarantine counts |
| `mart_text_themes_weekly` | week × study × product × theme × sentiment | Mentions, share of comments, mean overall liking of mentioners, up to 3 sample `answer_key`s, never from a counts-only theme (`health_quitting`) or an unclassified comment |

**Small-cell suppression (Decision, revised).** Daily marts store full, additive counts and sums and are never suppressed in dbt. Nulling them at the date × study × product × sample-source grain would make every weekly or study-level total in Superset wrong. Suppression applies after aggregation, at whatever grain a chart shows. The minimum reporting base is n = 30 (`reporting.min_cell_size`; `regulated: true` refuses anything lower):

- Every Superset dataset metric is wrapped as `case when sum(n) >= <min_cell_size> then <metric> end`. `make superset-metrics` (a small generator in `infra/superset/`) writes these expressions into the dataset YAML in `infra/superset/assets/`, so no chart uses an unwrapped metric.
- The `client_viewer` Superset role sees only the aggregated mart datasets, has no SQL Lab access and cannot open the per-response wide marts (`mart_survey__<survey_key>`). Wide marts belong to the agency's `analyst` role, which is treated as having access to pseudonymized health data (C6).
- Tests: a CI check fails if any dataset metric in `infra/superset/assets/` lacks the wrapper; a dbt test asserts that study-level totals summed from `mart_field_disposition` equal a direct count from `core.fact_response`.

Metric definitions used everywhere (always from counts and sums, never averages of averages):

- **Overall liking**: mean on the 9-point hedonic scale (1 = dislike extremely, 9 = like extremely), with n and standard deviation; top-2-box (8–9) as a secondary.
- **Purchase intent**: top-2-box share (4–5, "probably" or "definitely would buy") on a 5-point scale, with n and a 95% interval.
- **Attribute ratings**: mean per attribute on its configured scale (hedonic 1–9 in the demo), with n.
- **JAR and penalty analysis**: on a 5-point just-about-right scale, groups are too little (1–2), just right (3) and too much (4–5). Penalty for a group = mean liking of the just-right group − mean liking of that group; weighted penalty = penalty × group share. A group is reported only when its share is at least 20% and its n at least `min_cell_size`.
- **Incidence**: qualified ÷ screened. Screened = responses that passed the age and consent gate and answered the smoker question; qualified = smoker answer in `screener.qualifying_values`. Purged responses are reported next to it as counts, never inside it.
- **NPS, CSAT, CES** stay supported question types with their usual definitions (NPS = % 9–10 minus % 0–6 on 0–10; CSAT = share of 4–5 on 1–5; CES = mean on 1–7). The demo does not use them.

### 3.7 Question changes, resubmissions, late data, replay

**Question changes.** Each question has a stable `question_key` in YAML.

- Wording change or renamed source field → same key, new version with a new `effective_from`. The answer joins the version valid on its local `submitted_date` (see the timezone rule at the top of section 3).
- New question mid-field → new key. Earlier responses have no row; drop-off marts treat it as "not asked" before its `effective_from`.
- Removed question → `effective_to` set; the wide mart keeps the column while any data exists.
- Scale change (0–10 to 1–5) → new key, unless the YAML declares a `comparability_group` with a mapping. Never mix scales silently.
- Field present in payloads but absent from config → `R010_unmapped_field` warning and a health-app entry.

**Resubmissions and partial responses.** Formbricks sends `responseCreated`, `responseUpdated` and `responseFinished` for one response id. All events are stored. `int_response_latest` keeps the newest by `source_event_at`, then `received_at`, then `event_id`; older ones get outcome `superseded`. The adapter assumes each event carries the cumulative answers; the contract test fails if a fixture shows deltas instead. A panelist who completes the same study twice keeps the first complete; later completes get `duplicate_superseded`.

**Late and out-of-order data.** Incremental models select by `received_at`, never `submitted_at`, so a late event is processed on the next run whatever its date. Aggregated marts are full-rebuild tables (cheap below 1M responses), so past days update automatically. Out-of-order Formbricks events resolve by `source_event_at`.

**Replay.** `make replay` truncates every dbt-owned schema, runs `dbt build --full-refresh`, and compares row counts and `md5(string_agg(...))` checksums per table with the previous build stored in `meta.table_checksum`. Equal checksums are the SC4 acceptance test.

### 3.8 Age and consent gate (`screen_and_pseudonymize`)

Surveys with `regulated: true` ask consent first and age band second. The first step of every transform run screens new raw events before anything else reads them. It runs as `privacy_admin` and replaces the former `pseudonymize_events` step.

1. For each `pending` event, map the consent, age and smoker answers through the options of the questions named in `screener` (same normalization as validation rule 2).
2. **Fail.** Consent answered and not `consent_value` → reason `no_consent`. Age answered and in `underage_values` → reason `underage`. `no_consent` wins when both apply. Every raw event of that response and its `privacy` rows are deleted in one transaction.
3. **Pass.** Consent equals `consent_value` and age is answered and not underage → all events of the response become `passed`; then identity fields are HMAC-hashed, `band` fields are banded and suppression is checked.
4. **Still pending.** A response that has not answered both questions stays `pending`, which staging never reads. After 24 h without a decision it is deleted with reason `screener_incomplete`.
5. **Counting.** `meta.purged_response_count` grows by one per response, when the deleted events include the response's opening event (`responseCreated`, `pulled_row`, `file_row` or the Apps Script submit). Later events of an already purged response fail again and are deleted without counting. Each run writes one `audit.privacy_action` row (`screen_purge`) with counts only.
6. **Reconciliation.** Reconciliation pulls apply the same screener in memory and never write or count failing responses, so a daily re-fetch cannot count them twice.
7. **Not regulated.** Surveys with `regulated: false` get `screen_state = 'not_regulated'` and skip steps 1–6.

Events for a survey no config maps (`R001_unknown_survey`) cannot be screened. In a regulated deployment they stay `pending`, `R001` raises a critical alert, and they are deleted after 7 days if still unmapped (counted under survey `unknown`, reason `screener_incomplete`). A failing response exists in raw for at most one transform cycle (about 6 minutes); the DPIA records this window. The nightly backup starts right after a gate run.

## 4. Repository structure and conventions

One monorepo, one `uv` workspace, one `docker compose` project. A client deployment is a fork or a copy of this repo plus its own `config/` and encrypted `secrets/`.

### 4.1 Layout

```text
survey-pipeline/
├─ README.md                      # 5-minute quickstart, screenshots, architecture link
├─ Makefile                       # demo | up | down | test | lint | seed | replay | backup | restore
├─ docker-compose.yml             # core services
├─ docker-compose.demo.yml        # generator + seeded dashboards
├─ .env.example                   # non-secret settings with comments
├─ pyproject.toml, uv.lock        # uv workspace root
├─ config/
│  ├─ deployment.yml              # timezone, retention defaults, alert channels, min cell size
│  ├─ sources/formbricks_main.yml # non-secret source settings (base URL, survey ids)
│  ├─ surveys/cig_product_test_q1.yml
│  ├─ demo/coffee_product_test.yml   # neutral backup demo config, same code
│  ├─ themes/product_test_tobacco.yml
│  └─ schema/survey.schema.json   # generated from Pydantic, used by editors
├─ apps/                          # things that run, one entrypoint or image each
│  ├─ receiver/                   # FastAPI app, per-source verifiers
│  ├─ orchestration/              # Dagster definitions: assets, sensors, schedules, resources
│  ├─ generator/                  # synthetic data CLI with ground-truth labels
│  └─ health_app/                 # FastAPI + Jinja2 + HTMX (P5)
├─ packages/                      # shared libraries; apps import them, never the reverse
│  ├─ pipeline_common/            # config models, settings, db, hashing, logging
│  ├─ privacy/                    # age and consent gate, HMAC, Presidio engine, erasure, retention
│  ├─ nlp/                        # language detection, sentiment, themes
│  └─ connectors/                 # LimeSurvey, Formbricks, Google Forms API clients
├─ transform/                     # dbt project
│  ├─ dbt_project.yml, profiles.yml (env vars only), packages.yml
│  ├─ models/staging/<source>/, models/intermediate/, models/core/, models/marts/
│  ├─ macros/                     # pivot_survey, jar_groups, rule macros
│  ├─ tests/                      # singular tests (accounting, PII scan helpers)
│  └─ seeds/                      # none at start; config lives in meta tables
├─ quality/soda/                  # data source config + contracts/*.yml
├─ db/migrations/                 # Alembic; db/roles.sql for roles and grants
├─ infra/superset/
│  ├─ superset_config.py
│  ├─ assets/                     # unzipped dashboard export (YAML), reviewed in PRs
│  └─ bootstrap.sh                # create admin, db connection, import assets
├─ integrations/google_forms/Code.gs   # Apps Script trigger, copied into each form
├─ infra/deploy/caddy/Caddyfile, infra/deploy/backup/, infra/deploy/scripts/
├─ secrets/                       # gitignored; *.example files document each secret
├─ docs/                          # architecture, data-model, runbook, privacy, dpia, onboarding, adr/, case-study, demo-script
├─ tests/e2e/, tests/contract/fixtures/<source>/, tests/support/, tests/load/
└─ .github/workflows/ci.yml, nightly.yml, release.yml
```

### 4.2 Conventions

| Area | Convention |
| --- | --- |
| Python | 3.12; `uv` for envs and lockfile; `ruff` lint + format; `mypy --strict` on `apps/*` and `packages/*`; `pytest` with `pytest-cov`; Pydantic v2 everywhere config or payloads cross a boundary |
| SQL / dbt | Lowercase keywords, one CTE per step, final `select` from the last CTE; `sqlfluff` with the dbt templater; every model has a YAML entry with description, grain and tests |
| dbt naming | `stg_<source>__<entity>`, `int_<entity>_<verb>`, `dim_<entity>`, `fact_<entity>`, `mart_<topic>_<grain>`, `mart_survey__<survey_key>` |
| Column naming | `snake_case`; `_at` = timestamptz UTC; `_date` = local date; `is_`/`has_` = boolean; `_key` = hashed or business key; `_id` = id from a source system |
| Keys | Deterministic hashes, never sequences, in dbt-owned tables (replay gives identical keys) |
| Dagster | Asset keys mirror schema.table; one job per cadence: `transform_15min`, `nightly`, `pull_limesurvey`, `health_5min`, `erasure` |
| Git | Trunk-based; short branches `feat/p2-quarantine`; Conventional Commits; PR template with the review checklists from 12C; tag `v0.<phase>.0` at each phase exit, `v1.0.0` after P6 |
| Environments | `dev` (laptop compose), `ci` (ephemeral compose in GitHub Actions), `demo` (public VM, synthetic data only), `prod` (client VM). `APP_ENV` selects settings; dbt targets of the same names |
| Non-secret config | YAML in `config/`, validated by Pydantic at load time and in CI (`pipeline config validate`) |
| Secrets | One file per secret in `secrets/`, mounted as Compose secrets at `/run/secrets/<name>`. Settings read `<NAME>_FILE` via `pydantic-settings`. Never in YAML, dbt vars, logs or Dagster run config. Client repos store them encrypted with `sops` + `age` |
| Secret inventory | `postgres_superuser`, one password per DB role, `hmac_key_v1`, `formbricks_main_webhook_secret` (`whsec_...`), `google_forms_shared_secret`, `limesurvey_api_password`, `superset_secret_key`, `smtp_password`, `slack_webhook_url`, `health_app_basic_auth`, `backup_age_public_key` |
| Time | Store UTC; convert in marts with `deployment.timezone`; never call `now()` inside dbt models (pass the run timestamp as a var) so replays are deterministic |
| Versions | Pin exact versions in `uv.lock`, Docker image tags by digest in `docker-compose.yml`, dbt packages in `packages.yml`. Upgrade one component per PR |

Baseline pins at project start (verify each against its release page the day you start): Python 3.12, Postgres 17, dbt-core 1.11.x with dbt-postgres 1.11 (1.12 is GA but `dagster-dbt` for Dagster 1.12 supports only up to 1.11, see ADR 0001; [dbt Core v1.12 GA, August 2026](https://www.getdbt.com/blog/dbt-core-v1-12-is-ga)), Dagster 1.12.x, Apache Superset 6.1.x ([6.1.0 release](https://github.com/apache/superset/releases/tag/6.1.0)), soda-postgres 4.x, presidio-analyzer/anonymizer 2.2.x, spaCy 3.8 with `fr_core_news_md` and `en_core_web_md`, Caddy 2.x.

**Decision on dbt v2.** dbt Labs shipped dbt 2.0 (the Rust-based runtime) in September 2026 ([dbt versions](https://docs.getdbt.com/docs/core-versions)). Start on the Python 1.12 line, which `dagster-dbt` supports today. Record an ADR and re-evaluate at P6.

## 5. Config specification

One YAML file per survey in `config/surveys/` defines everything the pipeline needs to ingest, map, clean, pseudonymize and report that survey. The Pydantic model `SurveyConfig` in `pipeline_common.config` is the source of truth; `survey.schema.json` is generated from it for editor autocomplete.

### 5.1 Field reference

| Key | Type | Required | Meaning |
| --- | --- | --- | --- |
| `spec_version` | int | yes | Version of this file format. Starts at 1; the loader refuses unknown versions |
| `survey_key` | slug `^[a-z][a-z0-9_]{2,40}$` | yes | Stable id used in tables, marts and dashboards. Never renamed |
| `display_name`, `owner` | string | yes | Shown in Superset and the health app |
| `status` | `active` \| `paused` \| `retired` | yes | `paused` stops alerts; `retired` stops ingestion and keeps data |
| `regulated` | bool | no, default `false` | `true` requires a `screener` block, turns on the age and consent gate (3.8), forces `pii.scan_free_text`, sets the reporting floor to 30 and makes `R001` critical |
| `source.system` | `formbricks` \| `limesurvey` \| `google_forms` \| `file` | yes | Selects the adapter |
| `source.instance` | string | yes | Matches `config/sources/<instance>.yml` and its secrets |
| `source.survey_ids` | list of strings | yes | Source-native ids; several allowed (FR and EN copies of one survey) |
| `source.ingest` | `webhook` \| `pull` \| `upload` | yes | Primary channel |
| `source.reconcile` | `none` \| `daily` | no, default `daily` | Reconciliation pull and count check |
| `source.freshness_target_minutes` | int | no, default 15 (pull: 20) | Used by health status and alerts |
| `languages` | list | yes | Allowed answer languages, first is default |
| `screener.consent_field`, `screener.consent_value` | question key, option key | if `regulated` | Consent question and the option that means explicit consent |
| `screener.age_field`, `screener.underage_values` | question key, list of option keys | if `regulated` | Age band question and the bands that fail the gate |
| `screener.smoker_field`, `screener.qualifying_values` | question key, list of option keys | no | Qualification question and qualifying answers; drives incidence |
| `study` | map | no | `study_key`, `client`, `category`, `methodology` (`monadic`), `field_start`, `field_end`, `target_completes`, `products` (blind code → `brand`, `variant`, `benchmark`), `sample_sources`, `quotas` (cell → target) |
| `respondent.identity_fields` | list of canonical PII names | yes | Fields hashed into `respondent_key`, in priority order |
| `pii.fields[]` | list | yes (may be empty) | Each: `source_field`, `canonical`, `action` (`hmac` \| `drop` \| `band`), `normalize` (`email` \| `phone_e164` \| `trim_lower` \| `none`), and for `band` a built-in bander (`age_10y`, `region_fr_be`): the precise value is replaced by its band before staging |
| `pii.scan_free_text` | bool | no, default `true` | Run Presidio on all `free_text` answers |
| `hidden_fields` | map | no | Canonical name → `source_field`; `panelist_id`, `sample_source`, `product_code`, `quota_cell`, `honeypot` are recognized names |
| `scales` | map | no | Reusable scales: `min`, `max`, `labels` (value → list of accepted labels, any language) |
| `questions[]` | list | yes | See below |
| `quality` | map | no | Overrides of the default flag thresholds and `excluded_flags` |
| `reporting.min_cell_size` | int | no, default from `deployment.yml` (30) | Minimum reporting base; `regulated: true` refuses values under 30 |
| `nlp.themes`, `nlp.counts_only_themes` | path, list | no | Theme taxonomy file; themes whose comments appear only as counts, never verbatim (`health_quitting` is always included when `regulated`) |
| `retention.raw_pii_days`, `retention.response_days` | int | no, defaults 30 and 730 | Tokenize raw PII after N days; delete responses after N days |

Each question:

| Key | Required | Meaning |
| --- | --- | --- |
| `key` | yes | Stable `question_key`, slug |
| `type` | yes | `hedonic` \| `purchase_intent` \| `jar` \| `likert` \| `single_choice` \| `multi_choice` \| `free_text` \| `numeric` \| `boolean` \| `nps` \| `csat` \| `ces` |
| `scale` | for scaled types | Name in `scales`. Implied when omitted: `hedonic` 1–9, `purchase_intent` 1–5, `jar` 1–5 with 3 = just about right, `nps` 0–10 |
| `position` | yes | Order in the survey, for drop-off |
| `conditional` | no | `true` if shown by branching logic; excluded from drop-off denominators |
| `source_fields[]` | yes | `id` plus optional `from` / `until` dates, for renamed fields |
| `labels[]` | yes | Wording history: `from` date + one text per language |
| `options` | for choice types | Option key → accepted labels |
| `attribute` | no | Attribute name for attribute ratings and JAR questions (e.g. `strength`) |
| `penalty_on` | for `jar` | Key of the `hedonic` question used in penalty analysis |
| `comparability_group` | no | Groups keys whose values can be trended together after mapping |
| `effective_to` | no | Date the question was removed |

### 5.2 Worked example

```yaml
# config/surveys/cig_product_test_q1.yml
# Fictional study: Halden Research, Ardent Tobacco Co., Norvane and Calder are invented; all data is synthetic.
spec_version: 1
survey_key: cig_product_test_q1
display_name: "Norvane product test, Q1 2027"
owner: "research-ops@halden-research.example"
status: active
regulated: true                           # age and consent gate, n >= 30, counts-only health comments

study:
  study_key: hr_2027_014
  client: "Ardent Tobacco Co."
  category: cigarettes
  methodology: monadic                    # each respondent tests one blind-coded product
  field_start: 2027-01-11
  field_end: 2027-02-26
  target_completes: 600
  products:
    P417: {brand: "Norvane", variant: "Original", benchmark: false}
    P452: {brand: "Norvane", variant: "Smooth", benchmark: false}
    P390: {brand: "Calder", variant: "Classic", benchmark: true}
  sample_sources: [panel_fr_a, panel_be_b]
  quotas:                                 # quota cell -> target completes
    fr_18_34: 150
    fr_35_plus: 250
    be_18_plus: 200

source:
  system: formbricks
  instance: formbricks_main
  survey_ids: ["clx7h3k2p0001fr", "clx7h3k2p0002en"]
  ingest: webhook
  reconcile: daily
  freshness_target_minutes: 15

languages: [fr, en]

screener:                                 # applied by screen_and_pseudonymize before any transform (3.8)
  consent_field: consent
  consent_value: "yes"                    # quoted: bare yes is a YAML boolean
  age_field: age_band
  underage_values: [under_18]
  smoker_field: smoker_type
  qualifying_values: [daily, occasional]

respondent:
  identity_fields: [panelist_id]          # HMAC; the demo collects no email or phone

pii:
  scan_free_text: true                    # forced on when regulated
  fields:
    - {source_field: postcode, canonical: postcode, action: band, band: region_fr_be, normalize: trim_lower}
    - {source_field: email, canonical: email, action: drop, normalize: email}   # dropped if a panel ever sends it

hidden_fields:
  panelist_id: pid                        # hashed: listed in identity_fields
  sample_source: src
  product_code: prod
  quota_cell: cell
  honeypot: website                       # bots fill it; humans never see it

scales:
  hedonic_9:
    min: 1
    max: 9
    labels:
      1: ["dislike extremely", "je n'aime pas du tout"]
      5: ["neither like nor dislike", "je n'aime ni ne déteste"]
      9: ["like extremely", "j'aime énormément"]
  jar_strength_5:
    min: 1
    max: 5
    labels:
      1: ["much too weak", "beaucoup trop léger"]
      3: ["just about right", "juste comme il faut"]
      5: ["much too strong", "beaucoup trop fort"]
  pi_5:
    min: 1
    max: 5
    labels:
      1: ["definitely would not buy", "je ne l'achèterais certainement pas"]
      5: ["definitely would buy", "je l'achèterais certainement"]

questions:
  - key: consent
    type: single_choice
    position: 1
    source_fields: [{id: q_consent}]
    options:
      "yes": ["yes, I agree", "oui, j'accepte"]
      "no": ["no", "non"]
    labels:
      - from: 2027-01-11
        en: "Your answers cover your smoking habits, which may be health data. Do you explicitly consent to their processing for this research?"
        fr: "Vos réponses portent sur vos habitudes tabagiques, qui peuvent constituer des données de santé. Consentez-vous explicitement à leur traitement pour cette étude ?"

  - key: age_band
    type: single_choice
    position: 2
    source_fields: [{id: q_age}]
    options:
      under_18: ["under 18", "moins de 18 ans"]
      "18_34": ["18-34", "18-34 ans"]       # quoted: bare 18_34 is the number 1834 in YAML 1.1
      "35_54": ["35-54", "35-54 ans"]
      55_plus: ["55 or over", "55 ans ou plus"]
    labels:
      - from: 2027-01-11
        en: "How old are you?"
        fr: "Quel âge avez-vous ?"

  - key: smoker_type
    type: single_choice
    position: 3
    source_fields: [{id: q_smoker}]
    options:
      daily: ["every day", "tous les jours"]
      occasional: ["occasionally", "occasionnellement"]
      former: ["I used to smoke", "j'ai arrêté"]
      never: ["never", "jamais"]
    labels:
      - from: 2027-01-11
        en: "How often do you smoke cigarettes?"
        fr: "À quelle fréquence fumez-vous des cigarettes ?"

  - key: overall_liking
    type: hedonic
    scale: hedonic_9
    position: 4
    source_fields: [{id: q_liking}]
    labels:
      - from: 2027-01-11
        en: "Overall, how much did you like the product you tested?"
        fr: "Globalement, dans quelle mesure avez-vous aimé le produit testé ?"

  - key: taste_liking
    type: hedonic
    scale: hedonic_9
    attribute: taste
    position: 5
    source_fields:
      - {id: q_taste, until: 2027-02-01}           # renamed in Formbricks on 1 February
      - {id: q_taste_liking, from: 2027-02-01}
    labels:
      - from: 2027-01-11
        en: "How much did you like the taste?"
        fr: "Dans quelle mesure avez-vous aimé le goût ?"
      - from: 2027-02-01
        en: "How much did you like the taste of the product?"
        fr: "Dans quelle mesure avez-vous aimé le goût du produit ?"

  - key: strength_jar
    type: jar
    scale: jar_strength_5
    attribute: strength
    penalty_on: overall_liking
    position: 6
    source_fields: [{id: q_strength}]
    labels:
      - from: 2027-01-11
        en: "The strength was…"
        fr: "L'intensité était…"

  - key: aftertaste_jar
    type: jar                                       # numeric rating question: implied 1–5 scale
    attribute: aftertaste
    penalty_on: overall_liking
    position: 7
    source_fields: [{id: q_aftertaste, from: 2027-01-25}]   # added mid-field
    labels:
      - from: 2027-01-25
        en: "The aftertaste was…"
        fr: "L'arrière-goût était…"

  - key: purchase_intent
    type: purchase_intent
    scale: pi_5
    position: 8
    source_fields: [{id: q_pi}]
    labels:
      - from: 2027-01-11
        en: "If this product were sold where you usually buy cigarettes, at your usual price, how likely would you be to buy it?"
        fr: "Si ce produit était vendu là où vous achetez habituellement vos cigarettes, à votre prix habituel, quelle est la probabilité que vous l'achetiez ?"

  - key: improvement_comment
    type: free_text
    position: 9
    conditional: true                               # shown only when overall_liking <= 5
    source_fields: [{id: q_comment}]
    labels:
      - from: 2027-01-11
        en: "What would you change about this product?"
        fr: "Que changeriez-vous dans ce produit ?"

quality:
  speeder: {median_ratio: 0.33, min_sample: 50, fallback_seconds: 20}
  straightline: {min_items: 4}
  excluded_flags: [bot_honeypot, bot_speed, speeder, duplicate_superseded, duplicate_payload]

reporting:
  min_cell_size: 30

nlp:
  themes: config/themes/product_test_tobacco.yml
  counts_only_themes: [health_quitting]             # counted, never shown verbatim

retention:
  raw_pii_days: 14                                  # the client's DPO decides; shorter than the default for health data
  response_days: 730
```

### 5.3 Validation rules (enforced by `pipeline config validate`, in CI and at load)

1. `survey_key` is unique across files; each `source.survey_ids` value belongs to one survey only.
2. Every scaled question references a defined scale; label lists never map one label to two values; labels are compared after `lower()`, trim and Unicode NFKC normalization.
3. `source_fields` date ranges for one question do not overlap and leave no gap after the first `from`.
4. A field id appears in only one of `questions`, `pii.fields`, `hidden_fields`.
5. Every `identity_fields` entry is a `pii.fields` canonical name with `action: hmac`, or a hidden field.
6. Changing a question's `type` or `scale` on an existing key fails validation: create a new key. The previous config comes from `git show origin/main:<file>` in CI (the workflow fetches `main`) and from the latest `meta.survey_config_version` row at load time. A survey with no previous config skips this rule.
7. `labels[].from` dates are ascending; every entry has every language in `languages`.
8. Removing a question that has data requires `effective_to`, not deletion of the entry (checked against the same previous config as rule 6).
9. `regulated: true` requires a complete `screener`. Its fields are keys of `single_choice` questions, its values are option keys of those questions, consent has position 1 and age band position 2, and `reporting.min_cell_size` is at least 30.
10. A `jar` question uses a 5-point scale and names a `hedonic` question in `penalty_on`.
11. `study.products` codes are unique; with more than one product, `hidden_fields.product_code` is required.

The loader (`pipeline config load`) stores the validated config as JSON in `meta.survey_config_version` (only when the hash changes) and rebuilds `meta.question_version`, `meta.field_map` and `meta.scale_label_map` in one transaction. dbt reads those tables; it never reads YAML.

### 5.4 Onboarding a survey (target: under 2 hours, zero code)

1. Copy `config/surveys/_template.yml`, fill it, run `make config-validate`.
2. Add the source secret to `secrets/` (or reuse the instance's).
3. Formbricks: create a webhook to `/hooks/<instance>`, events `responseCreated`, `responseUpdated`, `responseFinished`. Google Forms: paste `Code.gs`, set the shared secret, install the trigger. LimeSurvey: nothing; the pull picks it up.
4. Submit one test response; confirm the health app shows it as `accepted` with no `R010_unmapped_field` warnings. For a regulated survey, also submit one under-18 response and confirm it never appears in staging and adds 1 to `meta.purged_response_count`.
5. Run `make superset-clone SURVEY=<key>` to copy the template dashboard bound to the new wide mart, then export it into `infra/superset/assets/`.

## 6. Phased roadmap

The plan is 339 hours including a 20% buffer: about 20 weeks to the MVP gate (end of P3) and 34 weeks to v1.0 at 10 h/week. Exam periods and holidays are not in that count; expect 38–42 calendar weeks in practice.

&#91;embedded content: roadmap · 7 phases by week, MVP gate and v1.0\]

P2 is the longest phase because quality rules and privacy share it; everything left of the MVP line is enough for a credible portfolio piece.

Every phase ends with a tagged release, its acceptance checklist ticked, the review checklists of 12C passed, and a short entry in `docs/changelog.md`. A phase is not done while any MUST box is open.

### P0 — Foundations (14 h + buffer = 17 h)

Tasks: repo, `uv` workspace, ruff/mypy/pytest, pre-commit (2 h) · Compose with Postgres, Dagster (webserver, daemon, code), Superset, Caddy; healthchecks on every service (4 h) · Alembic baseline: schemas, `raw`, `meta`, roles and grants (3 h) · GitHub Actions: lint + unit tests + `docker compose config` (2 h) · generator v0: clean Formbricks-shaped product-test payloads (adult, consenting respondents only), `--rate` and `--count` flags (3 h).

- [x] MUST: `make up` starts all services healthy on a clean clone in under 5 minutes.
- [x] MUST: CI is green on `main`; secrets come only from `secrets/*` files.
- [x] MUST: ADR-001 (stack), ADR-002 (single Postgres, schemas and roles) written.

### P1 — Webhook → raw → long model → first product-scores dashboard (48 h + buffer = 58 h)

Deliverables: Formbricks receiver, raw table, minimal config loader, long-format core, debounced sensor, first dashboard as code.

| Task | Hours |
| --- | --- |
| Receiver: `/hooks/{instance}`, Standard Webhooks verification, size limit, `ON CONFLICT DO NOTHING`, rejection log | 8 |
| Contract tests with recorded Formbricks fixtures (created, updated, finished, unsigned, bad signature, oversized) | 3 |
| Minimal config loader: `survey_key`, `survey_ids`, question keys and field ids into `meta` tables | 4 |
| dbt: `stg_formbricks__events`, `stg_events`, `stg_answers_long`, `int_response_latest`, `dim_survey`, simple `dim_question`, `fact_response`, `fact_answer`, `mart_product_scores` (liking and purchase intent only) + PK tests | 10 |
| Dagster: dbt assets via `dagster-dbt`, debounced sensor, `record_pipeline_run`, queue limit 1 | 8 |
| Superset: DB connection as `bi_ro`, datasets, "Product scores" dashboard (liking by product, distribution, by sample source), export to `infra/superset/assets/`, import in `bootstrap.sh` | 7 |
| E2E test: generator → receiver → mart row counts | 4 |
| README quickstart, ADR-003 (ingestion contract), ADR-004 (incremental strategy) | 4 |

- [x] MUST: 1,000 generated responses appear in `mart_product_scores` with correct counts (E2E test).
- [x] MUST: Sending each webhook twice yields the same counts (SC3 smoke version).
- [x] MUST: A bad signature returns 401 and creates a `meta.ingest_rejection` row, no raw row.
- [x] MUST: p95 submission-to-mart latency under 15 min over a 2-hour generator run. *Measured over 98 minutes (1,179 events, 20 runs, none failed): p50 2.7, p95 5.0, p99 5.3 minutes; the session ended before 120 minutes.*
- [x] MUST: Dashboard rebuilt from repo on a fresh `make up` with no manual clicks.
- [x] SHOULD: Receiver p99 under 300 ms at 20 req/s.

### P2 — Cleaning, quality gates, age and consent gate, PII pseudonymization (60 h + buffer = 72 h)

| Task | Hours |
| --- | --- |
| Rule evaluation models, `quarantine.rejected_records`, `rejection_history` writer, `int_event_outcome` + accounting test (SC6) | 10 |
| Quality signals and flags; generator defects with ground-truth labels (bots, speeders, straightliners, duplicates, partials, Likert-as-text, inconsistent labels, under-18 and no-consent responses) | 10 |
| Full dbt test suite; Soda contracts on `core`; parse results into `meta.quality_check_result` | 6 |
| Pseudonymization inside `screen_and_pseudonymize`: normalization, HMAC-SHA256, banding, key registry, suppression check; PII fields excluded from staging | 6 |
| Age and consent gate in `screen_and_pseudonymize`: `screen_state`, raw deletion, `meta.purged_response_count`, `screen_purge` audit row, SC13/SC14 tests, `docs/dpia.md` template | 4 |
| Presidio engine FR/EN with spaCy models, custom recognizers (FR phone, order numbers), `redact_free_text` asset | 8 |
| DB roles least privilege; PII scan test over `core` and `marts` (SC9) | 4 |
| Retention tokenization job + `audit.privacy_action` | 4 |
| Erasure job (delete mode), verification query, suppression, E2E test (SC10) | 8 |

- [x] MUST: SC5 recall and precision ≥ 0.90 on the defect dataset. *All seven flags 1.00 on 700 generated responses, against truth computed by the same rules (so it checks the implementation, not the thresholds).*
- [x] MUST: SC6 accounting test passes: every raw event has exactly one outcome.
- [x] MUST: SC9: zero emails, phones or IBANs in `core`/`marts`; `bi_ro` cannot `select` from `raw` or `privacy` (tested).
- [x] MUST: SC10 erasure E2E passes, including a re-sent webhook for the erased person being suppressed.
- [x] MUST: SC13 and SC14 pass: no under-18 or no-consent response in any layer, each counted once in `meta.purged_response_count`.
- [x] MUST: The HMAC key never appears in logs, dbt `target/`, or Dagster run config (grep test in CI).
- [x] SHOULD: Presidio recall ≥ 0.90 on 100 synthetic comments seeded with FR/EN names, emails, phones. *Recall 0.99 on 120 seeded values (names, emails, phones) with the small spaCy models; 0 of 20 clean comments altered. The medium models score 1.00 but need about 750 MB: the gate was OOM-killed in the 1 GB Dagster container on the first live run. The set is small and synthetic: real comments will be messier.*

### P3 — Schema evolution and config-driven onboarding (40 h + buffer = 48 h)

| Task | Hours |
| --- | --- |
| Full `SurveyConfig` Pydantic model, JSON Schema export, `pipeline config validate` CLI | 6 |
| Loader into `meta.survey_config_version`, `question_version`, `field_map`, `scale_label_map` | 5 |
| SCD2 `dim_question`; answer → version join on `submitted_at`; `pivot_survey` macro for wide marts | 5 |
| `R010_unmapped_field` drift detection and listing | 2 |
| Generator scenarios: taste question renamed on 1 February, aftertaste JAR added 25 January, FR/EN label variants | 4 |
| LimeSurvey RemoteControl pull connector with cursor + reconciliation | 8 |
| Google Forms: `Code.gs` with HMAC signing, receiver verifier, nightly `responses.list` reconciliation | 4 |
| CSV/Excel upload endpoint (`openpyxl`, `pandas` read only), one batch per file | 4 |
| `docs/onboarding-a-survey.md`, timed onboarding run | 2 |

- [ ] MUST: SC7: a LimeSurvey in-home use test onboarded with changes only in `config/` and `secrets/`, timed under 2 h, recorded.
- [ ] MUST: SC8: rename scenario produces a gap-free overall liking and taste liking trend.
- [ ] MUST: Invalid YAML fails CI with a message naming the file, key and rule.
- [ ] MUST: SC4 replay checksums equal before and after a full rebuild.
- [ ] MVP gate: record a 5-minute demo video and publish v0.3.0. Stop here if time runs out; the project is already portfolio-worthy.

### P4 — Research marts and nightly NLP (50 h + buffer = 60 h)

| Task | Hours |
| --- | --- |
| `dim_study`, `dim_product`, `dim_sample_source` from the `study` block; quota targets | 5 |
| Panel-profile import (CSV, `panelist_id` hashed in Python), `dim_panelist`; analysis only | 5 |
| Research marts: product scores, JAR penalty, field disposition, quota progress, question drop-off, quality; suppression under n = 30 | 8 |
| Wide marts for every configured survey; tests on generated columns | 6 |
| NLP: `lingua` detection, XLM-R sentiment, theme taxonomy via multilingual embeddings (with the counts-only `health_quitting` theme), model cache volume, evaluation on 200 hand-labelled synthetic comments | 14 |
| Nightly rescoring of quality flags | 3 |
| Dashboards: Product scores, JAR penalty, Fieldwork (disposition, incidence, quotas), Response quality, Voice of the consumer | 7 |
| `docs/metrics.md` with definitions and caveats (liking, purchase intent, JAR penalty, incidence, base sizes, monadic comparisons, non-response bias) | 2 |

- [ ] MUST: Mean overall liking and purchase-intent top-2-box by product in Superset equal a hand-computed SQL check for 3 products; JAR penalties equal a spreadsheet calculation.
- [ ] MUST: Theme classifier macro-F1 ≥ 0.70 and sentiment accuracy ≥ 0.80 on the labelled set; results stored in `docs/nlp-eval.md`.
- [ ] MUST: Nightly job finishes in under 30 min for 50k comments on 4 vCPU.
- [ ] MUST: Cells with n < 30 show no metric in any dashboard.
- [ ] MUST: No `health_quitting` or unclassified comment appears verbatim in any mart or dashboard (dbt test `no_counts_only_verbatims_in_marts`).

### P5 — Pipeline health web app and alerting (36 h + buffer = 43 h)

| Task | Hours |
| --- | --- |
| `compute_source_health`: freshness, volume vs 4-week same-hour baseline, status rules | 6 |
| `evaluate_alerts`: rules, open/re-notify (every 60 min)/resolve, email (SMTP) and Slack incoming webhook | 8 |
| Health app pages: Overview, Sources, Data quality, Quarantine, Privacy (erasures, purged-response counts), Runs; read-only role `health_ro` | 14 |
| Caddy basic auth in front of the app; no write endpoints (tested) | 2 |
| E2E: pause generator → volume alert; break a test → test-failure alert; resume → resolved | 4 |
| Dead-man switch: hourly heartbeat ping from Dagster to an external monitor | 2 |

- [ ] MUST: SC11 passes; alerts carry counts and names only, no respondent data.
- [ ] MUST: Overview page answers "can I trust today's numbers?" with one status per survey and its reason.
- [ ] MUST: Every number on the app links to the query or table that produced it (shown in a tooltip or footer).
- [ ] SHOULD: Pages load in under 1 s on the demo dataset.

### P6 — Packaging, docs, demo, case study (34 h + buffer = 41 h)

| Task | Hours |
| --- | --- |
| `make demo`: seeded 90 days of history, live generator, imported dashboards | 6 |
| Backup and restore scripts, restore drill, erasure replay after restore | 5 |
| Docs: architecture, runbook, privacy, all ADRs current | 8 |
| Case study, demo script, 5–7 min video | 8 |
| Hardening: Trivy image scan, `pip-audit`, pins by digest, release workflow, v1.0.0 | 4 |
| Client-readiness review fixes | 3 |

- [ ] MUST: SC12: `make demo` timed under 10 min on a clean 16 GB laptop.
- [ ] MUST: A restore drill from last night's backup completes in under 2 h with checksums matching.
- [ ] MUST: Someone who has never seen the repo runs the demo from the README alone.
- [ ] MUST: Client-readiness checklist (12C) fully passed.

## 7. Testing strategy

The synthetic generator is the test oracle: it emits every payload together with a ground-truth file (`expected_outcome`, `expected_flags`, `expected_question_key`), so tests compare pipeline output to known truth instead of eyeballing dashboards.

| Layer | Tool | Runs | Scope |
| --- | --- | --- | --- |
| Unit (Python) | pytest, Hypothesis | pre-commit (fast subset), every PR | Pure functions: normalization, HMAC, signature verification, config validation, label mapping, quality rules in Python |
| Contract (webhooks, pulls) | pytest + recorded fixtures in `tests/contract/fixtures/<source>/` | every PR | Receiver accepts valid payloads and rejects malformed ones; adapters parse every fixture into the common envelope |
| dbt tests | dbt generic + singular, `dbt_utils`, `dbt_expectations` | every PR (ci target), every run in prod | Keys, relationships, accepted values, accounting, ranges |
| Data contracts | Soda Core 4 | every transform run | Schema and row-level contracts on `core.fact_response`, `core.fact_answer`, `core.dim_question` |
| Integration | pytest + `docker compose` (testcontainers optional) | every PR | Receiver → Postgres; Dagster job in-process against a test DB |
| End-to-end | pytest driving the generator | every PR (small: 2k events), nightly (large: 50k events + defects) | Full path to marts; SC3–SC6, SC8–SC11 |
| Idempotency / replay | pytest + `make replay` | nightly | Checksums equal after full rebuild; duplicate and out-of-order delivery |
| Load | Locust | nightly and before release | Receiver latency and throughput (SC2) |
| Security | `pip-audit`, Trivy, secret grep | every PR | Vulnerable deps, image CVEs, key leakage |

### 7.1 Example test cases

Unit:

- `test_formbricks_signature_valid`: body + `webhook-id` + `webhook-timestamp` signed with the `whsec_` secret verifies; one changed byte fails.
- `test_signature_rejects_stale_timestamp`: timestamp older than 5 minutes is rejected (replay attack).
- `test_panelist_id_normalization`: `" PNL-00417 "` and `"pnl-00417"` give the same HMAC.
- `test_label_mapping_nfkc`: `"J’aime énormément"` (curly apostrophe) maps to 9 on the hedonic scale.
- `test_screener_decision`: consent refused → `no_consent`; consent given and `under_18` → `underage`; consent given and age unanswered → `pending`; both answered and adult → `passed`.
- `test_config_rejects_overlapping_field_dates` and `test_config_rejects_type_change_on_existing_key`.

Contract:

- Each Formbricks event type parses to the envelope with `source_response_id`, `finished`, `source_event_at`.
- An unsigned payload for an instance configured with a secret returns 401.
- A 600 KB body returns 413 and writes nothing to `raw`.
- A payload whose `data` is not an object is stored (it passed auth) and lands in quarantine as `R002_unparseable`.

dbt (generic on every model, singular where named):

- `unique` + `not_null` on every primary key; `relationships` from facts to dimensions.
- `accepted_values` on `parse_rule`, `severity`, flags.
- `dbt_expectations.expect_column_values_to_be_between` on `value_numeric` per scale.
- `raw_events_fully_accounted`: count of raw events = count of `int_event_outcome` rows, each with one outcome.
- `jar_groups_consistent`: too little + just right + too much = n in every `mart_jar_penalty` row.
- `incidence_in_range`: qualified ≤ screened and 0 ≤ incidence ≤ 1 in every `mart_field_disposition` row.
- `question_versions_do_not_overlap` per `(survey_key, question_key)`.
- `no_plaintext_pii_in_marts`: regex scan for email, phone and panelist-id patterns over text columns in `core` and `marts`.
- `no_counts_only_verbatims_in_marts`: no text or sample key in `marts` belongs to a `health_quitting` or unclassified comment.

End-to-end:

- `test_no_loss_no_dupes` (SC3): 10,000 events, 15% duplicated, receiver restarted twice mid-run; final distinct responses equal ground truth.
- `test_quality_flags` (SC5): precision and recall per flag ≥ 0.90.
- `test_rename_continuity` (SC8): after the 1 February rename, `taste_liking` has data on every field day.
- `test_erasure_end_to_end` (SC10): erase one respondent, count rows for their keys in every table = 0, re-send their webhook, confirm `suppressed`. Variant: start a transform run, submit the erasure mid-run, confirm the erasure waits and the respondent is absent after both finish.
- `test_underage_purged_everywhere` (SC13): 3% under-18 responses; after one run, 0 rows for them in every table, none ever seen by staging, and `meta.purged_response_count` equals ground truth.
- `test_no_consent_purged_everywhere` (SC14): same for refused consent (`no_consent`) and unanswered consent (`screener_incomplete` after 24 h, with the clock fixture).
- `test_purge_counts_once_per_response`: a purged Formbricks response later sends `responseUpdated` and `responseFinished`; the count stays 1, and a reconciliation pull adds nothing.
- `test_stopped_source_alerts` (SC11): stop generator for one survey, advance the clock fixture, confirm an open `volume_drop` alert.

Idempotency and replay:

- `test_full_replay_is_deterministic` (SC4): build, store checksums, truncate dbt schemas, rebuild, compare.
- `test_out_of_order_events`: `responseFinished` received before `responseUpdated` yields the finished answers.
- `test_late_event`: an event with `submitted_at` 9 days ago updates `mart_field_disposition` for that day.
- `test_concurrent_sensor_ticks`: two ticks while a run is in progress launch no second run.
- `test_pull_cursor_resume`: a LimeSurvey pull killed mid-batch resumes without gaps or duplicates.

### 7.2 Rules

- Every bug fixed gets a regression test first.
- Coverage gate: 80% lines on `receiver`, `privacy`, `pipeline_common`; no gate on `orchestration` glue.
- Fixtures contain synthetic data only. Real client payloads never enter the repo; anonymize them with the generator's `--shape-from` option instead.

## 8. Security and privacy requirements

The pipeline processes personal data for the client, which makes the client the controller and whoever operates it a processor. In the demo scenario every response is treated as possible health data (smoking habits, GDPR art. 9), so the strictest settings are the defaults: explicit consent, a DPIA, a reporting floor of n = 30 and counts-only health comments. Every requirement below is testable; the client's DPO decides policy values (retention, lawful basis), the pipeline enforces them.

### 8.1 Webhook authentication

| Source | Mechanism | Receiver checks |
| --- | --- | --- |
| Formbricks | Standard Webhooks: per-webhook `whsec_` secret; headers `webhook-id`, `webhook-timestamp`, `webhook-signature` = base64 HMAC-SHA256 of `id.timestamp.body` ([Formbricks docs](https://formbricks.com/docs/xm-and-surveys/core-features/integrations/webhooks)) | Signature over the raw bytes before JSON parsing; constant-time compare (`hmac.compare_digest`); any `v1,` entry may match (secret rotation); timestamp within ±5 min; reject if the secret file is missing (fail closed). Webhooks created before Formbricks added signing have no secret: recreate them |
| Google Forms (Apps Script) | Shared secret; script sends `X-Signature: sha256=<hex HMAC(secret, timestamp + "." + body)>` and `X-Timestamp` using `Utilities.computeHmacSha256Signature` | Same as above; secret stored in Script Properties, never in code. The payload MUST carry `responseId` (`FormResponse.getId()`) and an `eventId` generated once per submission and reused on retries; the receiver rejects payloads without them (400), so dedupe never falls back to the body hash, which would merge two identical anonymous responses |
| LimeSurvey, Google Forms API | Outbound pull with credentials | API user with read-only survey permission; credentials in secret files |
| CSV/Excel upload | Behind Caddy basic auth, `upload` role | Extension and MIME allowlist (`.csv`, `.xlsx`), 20 MB cap, formulas ignored (`openpyxl` `data_only=True`), no macros (`.xlsm` rejected) |

All endpoints: HTTPS only via Caddy; 512 KB body limit (upload: 20 MB); rate limit 50 req/s per source path (`slowapi`); request id in every log line; no payload bodies in logs.

### 8.2 Database roles (least privilege)

| Role | Can read | Can write | Used by |
| --- | --- | --- | --- |
| `ingest_rw` | nothing | `insert` on `raw.response_event`, `raw.ingest_batch`, `meta.ingest_rejection` | receiver, pull assets |
| `transform_rw` | `raw`, `privacy`, `meta` | dbt-owned schemas; `insert`/`update` on `privacy.event_respondent`, `privacy.text_redaction`, `meta.*` | Dagster code location, dbt |
| `privacy_admin` | all | `delete` on `raw`, `privacy`, dbt schemas; `update` on `raw.response_event` (tokenization, `screen_state`); `insert` on `audit` and `meta.purged_response_count` | age and consent gate, erasure and retention jobs only |
| `bi_ro` | `marts` | nothing | Superset |
| `health_ro` | `meta`, `quarantine` counts view, `privacy` status views (no keys) | nothing | health app |
| `backup` | all (`pg_read_all_data`) | nothing | `pg_dump` |

`ingest_rw` has no `select`, so the receiver uses plain `INSERT … ON CONFLICT DO NOTHING` without `RETURNING` (which needs `select` on the returned columns) and logs duplicates from the driver's row count (0 = conflict). No application uses the superuser. `public` schema `create` is revoked. Default privileges are set so new dbt tables inherit grants. A test logs in as `bi_ro` and asserts `select` on `raw.response_event` fails.

### 8.3 PII handling

1. Classification lives in the survey YAML (`pii.fields`, `identity_fields`, `free_text`). Unlisted fields are treated as non-PII but flagged `R010` until mapped, so a new email field never flows downstream unreviewed.
2. Identity values (`panelist_id`) are normalized and hashed with HMAC-SHA256 (key ≥ 32 random bytes, `key_version` recorded) in the Python asset. The same key and normalization hash the panel-profile import, which makes the profile join possible without plaintext. The profile is used for analysis only, never to contact, re-target or profile respondents. Fields with `action: band` (postcode, exact age) are replaced by their band before staging.
3. Free text is redacted by Presidio before it reaches `core`; until redaction completes, `fact_answer_text` has no row for it.
4. `raw` keeps plaintext for `retention.raw_pii_days` (default 30) for debugging and reprocessing. Then retention tokenization replaces PII values in the payload with `hmac:v1:<hex>` and free text with its redacted version. Replays still work because downstream only needs the tokens.
5. Key rotation: add `hmac_key_v2`, re-hash from `raw` where plaintext still exists, otherwise keep v1 tokens and map them in a `privacy.key_migration` table. Rotation is rare; document it in the runbook, do not automate it in v1.
6. Logs, alerts, Slack messages and Superset never contain respondent identifiers or free text.
7. Comments in a counts-only theme (`health_quitting`) and comments not yet classified never appear verbatim in `marts` or dashboards; they count in theme mentions only.
8. Under-18 and no-consent responses are deleted from raw by the gate (3.8); only `meta.purged_response_count` remains.

### 8.4 Audit trail

- `audit.privacy_action` (append-only, protected by trigger) records every gate purge (counts only), erasure, tokenization, deletion, key rotation and post-restore erasure replay with actor, target, row counts and run id.
- `meta.pipeline_run` records every run with git sha; `meta.survey_config_version` records every config with git commit.
- Postgres `log_connections` and `log_disconnections` on; `pgaudit` for `select` on `raw` and `privacy` (SHOULD, P6).
- Superset: `logs` table kept 180 days for dashboard access history.

### 8.5 GDPR considerations

| Topic | What the pipeline provides | What the client decides |
| --- | --- | --- |
| Lawful basis and notice | Consent question first; the gate deletes responses without explicit consent (art. 9(2)(a)); documentation template | Consent wording, how consent is recorded and withdrawn, privacy notice |
| Minors | Age band asked second; the gate deletes under-18 responses before any transform; daily counts only | Age checks at recruitment by the panel provider |
| Data minimization | `drop` and `band` actions; only hashes and bands downstream; no contact data collected in the demo | Which fields to collect at all |
| Pseudonymization | HMAC with separated key; still personal data | Who may hold the key |
| Retention | `raw_pii_days`, `response_days`, automatic jobs with audit | Retention periods |
| Erasure (Art. 17) | Request intake by `panelist_id` (through the panel provider), propagation through every layer, suppression of re-ingestion, verification query, due date tracking | Identity verification of the requester; erasure in Formbricks/LimeSurvey/Google and at the panel provider, which the pipeline cannot reach |
| Access (Art. 15) | Export of all rows for one respondent key as JSON (`make subject-export`, P6 SHOULD) | Response process and deadline |
| Records of processing | `docs/privacy.md` template: data categories, purposes, recipients, retention | Final record |
| DPIA | `docs/dpia.md` template: health-data processing, minors gate, NLP, panel-profile join, retention, residual risks (including the gate's one-cycle window) | Final DPIA; very likely required for health data at this scale |
| Processor terms | Checklist for a DPA if you operate the deployment | Signing the DPA |
| Residency | EU VM by default; no third-party processors in the data path | Hosting provider |
| Backups | Erasure ledger exported nightly; replayed after any restore | Backup retention (default 35 days) |

**Erasure and transforms never overlap (Decision).** A transform run that read raw before an erasure committed could write the erased respondent back into `core` or `marts` after verification passed. The `erasure` job therefore carries the Dagster tag `transform` (queue limit 1, shared with `transform_15min` and `nightly`). As a second guard against manual dbt runs, every transform run holds a session-level `pg_advisory_lock(<transform lock id>)` on a dedicated connection for its whole duration, and the erasure transaction takes the same lock first. `verified_at` is set only after the verification query passes twice: inside the erasure transaction, and again after the next completed transform run.

The erasure job runs in one transaction per request: resolve `respondent_key`s from `identifier_hmac` → collect `event_id`s and `response_key`s → delete from marts, core, intermediate, staging, quarantine, `privacy.text_redaction`, `privacy.event_respondent`, then `raw.response_event` → insert into `privacy.suppression` → run the verification query (0 rows in every table) → set `completed_at`, `verified_at` → write `audit.privacy_action` → invalidate Superset cache. `anonymize` mode (drop identity links and free text, keep numeric answers) is available only when the client's DPO confirms in writing that it satisfies their obligations.

## 9. Operations

Operations rely on three signals: the `meta` tables (what the pipeline did), the health app plus alerts (whether data is trustworthy now), and container logs (why something broke). Recovery almost always means "fix, then replay from raw", because raw plus config can rebuild everything else.

### 9.1 Logging

- `structlog` JSON to stdout in every Python service; fields: `ts`, `level`, `service`, `event`, `request_id` or `run_id`, `source_instance`, `survey_key`, `event_id`, `duration_ms`. Never payloads, identifiers or free text.
- Docker `json-file` driver with rotation (`max-size: 20m`, `max-file: 5`).
- Dagster keeps run logs in its own DB; dbt `run_results.json` is parsed into `meta.quality_check_result` and `meta.pipeline_run`.
- Postgres: `log_min_duration_statement = 1000` ms, `pg_stat_statements` enabled.

### 9.2 Monitoring and alert rules

| Rule | Condition (defaults) | Severity |
| --- | --- | --- |
| `freshness_breach` | Newest mart row for a survey is older than `freshness_target_minutes` + 10 while raw has newer events | critical |
| `volume_drop` | Last-hour events < 30% of expected and expected ≥ 5 | warn after 1 h, critical after 3 h |
| `reconcile_gap` | Daily source count − raw count > max(5, 1%) | warn |
| `run_failed` | 2 consecutive failed `transform_15min` runs, or any failed `nightly` | critical |
| `test_failure` | Any dbt test or Soda check with severity `error` failing | critical |
| `quarantine_spike` | Quarantined share of last 24 h events > 5%, or any new `R001`/`R002` | warn |
| `screener_purge_spike` | Purged share of a survey's last 24 h responses > 10% (likely a panel targeting problem) | warn |
| `signature_failures` | > 20 rejected requests in 15 min on one path | warn |
| `erasure_overdue` | A request not `completed` within 7 days of `requested_at` (legal due date is 30) | critical |
| `heartbeat_missing` | External monitor gets no hourly ping | critical (sent by the external monitor) |

An alert opens once per `(rule_key, scope)`, re-notifies every 60 minutes while open, and resolves automatically when the condition clears, with a resolution message.

### 9.3 Backup and restore

- Nightly at 03:00: `pg_dump -Fc` of the warehouse, Dagster and Superset databases; encrypted with `age` to the client's public key; copied off-host with `rclone` to an S3-compatible bucket the client owns.
- Retention: 7 daily + 4 weekly (35 days), matching the erasure-replay window.
- Also backed up: `config/`, encrypted `secrets/` (via git), the erasure ledger (export of `privacy.erasure_request` + `privacy.suppression`, written to a separate path).
- Targets: RPO 24 h for the database, effectively lower for responses because daily reconciliation pulls refetch them from sources; RTO 2 h.
- Restore runbook: provision VM → `make up` with restored secrets → `pg_restore` → apply erasure ledger newer than the backup (`make erasure-replay`) → run reconciliation pulls → `dbt build` → verify checksums and counts. Drill once per release and quarterly in production.
- SHOULD (after v1.0): pgBackRest with WAL archiving for point-in-time recovery.

### 9.4 Failure modes

| Failure | Detected by | Impact | Recovery |
| --- | --- | --- | --- |
| Receiver down | Caddy 502s, `heartbeat`, `volume_drop` | Events lost unless the source retries (confirm Formbricks behaviour; Apps Script retries only if Code.gs implements it) | Restart; daily reconciliation backfills gaps |
| Postgres down | Receiver returns 503, `run_failed` | No ingestion; events lost unless the source retries | Restart; restore if corrupted; reconcile |
| Webhook deleted or secret rotated in source | `volume_drop`, `signature_failures` | Silent data gap | Recreate webhook or update secret; reconcile backfills |
| Source payload shape changes | Contract test in CI; `R002`/`R010` spike | Responses quarantined or fields ignored | Update adapter or YAML; next run reprocesses from raw |
| Unmapped label (new answer option) | `R012` in quarantine | Answer excluded | Add label to the YAML scale; reprocess automatically |
| dbt model fails | `run_failed`, Dagster UI | Marts stale | Fix, rerun; incremental overlap catches up |
| Incremental drift (bug) | Nightly full-build checksum differs from incremental | Wrong numbers | Full refresh; add a regression test |
| Sensor stuck or daemon dead | `freshness_breach` with raw growing | Marts stale | Restart `dagster-daemon` |
| NLP job OOM or slow | Nightly run failure or > 60 min | Themes stale; core unaffected | Reduce batch size; models already cached locally |
| Disk full | Docker healthcheck, `df` check in `health_5min` asset (warn at 80%) | Everything stops | Expand volume; prune logs; check raw growth |
| Erasure job fails mid-way | `erasure_overdue`; transaction rollback leaves no partial state | Delay only | Fix, rerun; idempotent by `request_id` |
| Age and consent gate fails | `run_failed`, events stuck in `pending` | Marts stale; nothing unscreened reaches staging (fails closed) | Fix, rerun; the gate is idempotent per response |
| Leaked HMAC key | Secret scan, incident report | Pseudonyms reversible by brute force on emails | Rotate key (runbook), notify the controller |
| Host dead | `heartbeat_missing` | Total outage | Restore runbook |

### 9.5 Performance expectations (demo VM: 4 vCPU, 16–24 GB RAM)

| Measure | Target |
| --- | --- |
| Receiver throughput | 50 req/s sustained, p99 < 300 ms |
| `transform_15min` run, 500 new events, 2M answer rows in core | < 4 min |
| Full rebuild (replay), 1M responses / 10M answers | < 45 min |
| Nightly NLP, 50k comments | < 30 min on CPU |
| Superset dashboard load, cached | < 2 s; uncached < 5 s |
| Health app page | < 1 s |
| Steady-state RAM | \~5 GB; peak \~7 GB during NLP |
| Storage growth | \~2 GB/year at 50k responses/month including indexes and raw JSON |

Indexes to create early: BRIN on `received_at` for raw; b-tree on `(survey_key, submitted_date)` in facts and marts; `(response_key)` on `fact_answer`. Add more only from `pg_stat_statements` evidence.

## 10. Documentation and portfolio deliverables

The documentation set has two audiences: an engineer who must run or extend the system, and a buyer who must trust it. Each document below has one owner file and a phase where it must exist.

| Deliverable | File | Audience | Must contain | First due |
| --- | --- | --- | --- | --- |
| README | `README.md` | Everyone | One-paragraph pitch, GIF of the dashboard, `make demo` quickstart, architecture image, links to docs, license | P1 (grows each phase) |
| Architecture | `docs/architecture.md` | Engineers, technical buyers | Mermaid diagram, data flow, freshness budget, the C1–C14 table, scaling limits | P1 |
| Data model | `docs/data-model.md` + `dbt docs` site | Engineers, analysts | Schemas, grains, keys, lineage graph, metric definitions | P2 |
| Onboarding a survey | `docs/onboarding-a-survey.md` | Client operators | The 5-step procedure, YAML reference, troubleshooting `R0xx` codes | P3 |
| Metrics guide | `docs/metrics.md` | Research analysts | Liking, purchase intent, attribute, JAR penalty and incidence definitions, base sizes, small-sample warning, what flags mean | P4 |
| Privacy | `docs/privacy.md` + `docs/dpia.md` | DPO, buyers | Data inventory, flows, health-data basis, age and consent gate, retention, erasure procedure, records-of-processing template, DPIA template, DPA checklist | P2 |
| Runbook | `docs/runbook.md` | Operators | Start/stop, every alert with diagnosis and fix, backup, restore drill, key rotation, upgrade procedure | P5 |
| ADRs | `docs/adr/NNNN-title.md` (MADR format) | Engineers, reviewers | Context, decision, alternatives, consequences | From P0 |
| Demo | `docker-compose.demo.yml`, `make demo` | Everyone | 90 days of seeded history, live generator, dashboards imported, health app populated | P6 (P1 minimal) |
| Case study | `docs/case-study.md` + PDF export | Buyers, recruiters | See outline below | P6 |
| Demo script | `docs/demo-script.md` | You | Timed walkthrough below | P6 |

ADRs to write, in order: 0001 stack choice · 0002 single Postgres with schema/role separation · 0003 ingestion contract and dedupe key · 0004 incremental strategy with overlap window · 0005 SCD2 from config history, no dbt snapshots · 0006 quarantine as model logic · 0007 pseudonymization in Python with HMAC · 0008 raw mutability limited to privacy jobs · 0009 Google Forms via Apps Script · 0010 theme taxonomy over topic modelling · 0011 alerting in Dagster, not the web app · 0012 dbt 1.x vs 2.0 · 0013 regulated-research gate (age and consent screening before any transform, health-data defaults, counts-only purges). Index and status: [`adr/README.md`](adr/README.md).

### 10.1 Case study outline (2 pages + appendix)

1. **Problem**: a research agency running product tests in three survey tools, liking scores and JAR penalties computed by hand in spreadsheets, under-18 and no-consent responses filtered manually, and health data sitting in exports.
2. **Constraints**: open source only, single tenant, small team to operate it, French and English data, a regulated subject (no tobacco advertising, adults only, possible health data).
3. **Solution**: diagram, the four layers, config-driven onboarding in one sentence.
4. **Hard parts and decisions**: the age and consent gate that deletes before any transform, survey schema changes (SCD2 from config), silent webhook failures (baseline + reconciliation), erasure through immutable raw data, quality flags with measured precision/recall.
5. **Results on the demo dataset**: SC1–SC14 measured values, with the test that proves each.
6. **What a client gets**: deployment in a week, onboarding a study in under 2 hours, a runbook, a health page, a DPIA template.
7. **Appendix**: stack and versions, data model diagram, sample dashboards.

### 10.2 Demo script (7 minutes)

| Time | Show | Say |
| --- | --- | --- |
| 0:00 | README, architecture diagram, fiction notice | The problem, the one-sentence solution, and why a regulated subject: fictional brands, synthetic data, research only |
| 0:45 | Terminal: `make demo` running; generator sending responses | Webhook in, 202 back in milliseconds |
| 1:15 | Generator sends an under-18 and a no-consent response; staging and the purged count | The gate deletes them before any transform; only a daily count remains |
| 2:00 | Superset "Product scores": liking and purchase intent by product | Fresh within 15 minutes; bases under 30 show no number |
| 2:45 | "JAR penalty" dashboard | Which attribute costs Norvane Smooth the most liking |
| 3:15 | Quality dashboard: bots and speeders excluded, toggle to include | Numbers you can defend; flags measured against ground truth |
| 3:45 | Rename a question in YAML, rerun, trend stays continuous | Survey changes do not break dashboards |
| 4:30 | Health app: stop the generator for one survey, alert arrives in Slack | Silent failures become loud |
| 5:15 | Erasure request by panelist id; verification shows 0 rows everywhere | GDPR built in, with an audit trail |
| 6:00 | "Voice of the consumer": themes and sentiment in FR/EN, `health_quitting` as a count | Open-source NLP, no data leaves the server, health comments never shown verbatim |
| 6:40 | Repo tree, ADRs, tests badge | How a client deploys it |

## 11. Risks, assumptions, open questions, what to cut first

The biggest risk is scope, not technology: 339 hours is about 8 months part-time, and the MVP gate at P3 exists so the project is valuable even if P4–P6 slip.

### 11.1 Risks

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Scope creep stalls the project before a demo exists | High | High | MVP gate at P3; cut list below; no new feature without removing one |
| The tobacco subject may put off some recruiters or clients | Medium | Medium | Frame it as a regulated-data showcase (age and consent gate, health data, advertising ban); keep a neutral backup demo config (`config/demo/coffee_product_test.yml`) that runs on the same code |
| Formbricks payload or webhook behaviour changes between versions | Medium | Medium | Pin Formbricks version in demo; contract fixtures per version; adapter isolated in one dbt model |
| Presidio misses PII in French free text | Medium | High | Custom FR recognizers; measured recall on a seeded set; analysts see redacted text only; manual spot checks per release |
| NLP models too heavy for the free-tier VM or laptop | Medium | Medium | Small models (MiniLM-class embeddings, base-size XLM-R); NLP job runs alone at night; cut to sentiment-only if needed |
| Model licenses block commercial resale | Medium | High | License check per model before P4 (see open questions); keep model choice in config |
| Synthetic data too clean to be convincing | Medium | Medium | Defect catalogue with rates per defect; ground-truth labels; one "bad week" scenario |
| Oracle free VM reclaimed or unavailable in region | Medium | Low | Recorded demo video; local `make demo`; low-cost paid VM as fallback |
| Dagster ownership change alters the open-source roadmap | Low | Medium | Thin orchestration layer; logic in packages and dbt |
| A panel provider will not share a stable `panelist_id` | Medium | Low | `identity_fields` falls back to anonymous; `dim_panelist` stays empty; quotas use in-survey screener answers |
| Burnout from exams plus weekend job | High | High | Plan 10 h/week, protect exam weeks, keep phases small and shippable |

### 11.2 Assumptions

- Respondents are adult panelists recruited by panel providers in France and Belgium; the survey link carries `panelist_id`, sample source, product code and quota cell as hidden fields.
- One deployment serves one company with fewer than 20 active surveys.
- Research analysts consume Superset dashboards; some write SQL in SQL Lab (the `analyst` role).
- Formbricks webhook events carry cumulative answers per response (verified in task 6 against Formbricks 6.2.3: `tests/contract/fixtures/formbricks/README.md`).
- The client provides an S3-compatible bucket and SMTP or Slack for alerts.
- Panel invitation counts are not available at first, so response rate is out of scope until panel providers supply send logs; incidence uses screened responses instead.

### 11.3 Open questions

1. Capacity: confirm the real hours per week; rescale section 6 if it differs from 10.
2. Which exact NLP models pass a commercial-use license check (sentiment and embedding)? Decide before starting P4.
3. Soda Core 4 license and feature set (failed-row extraction was missing in the first v4 release): confirm at pin time, or cut Soda.
4. Does each target client's DPO accept `delete` as the only erasure mode, or require `anonymize`?
5. Formbricks retry policy on non-2xx responses: confirm in P1; it decides how much the reconciliation pull must cover.
6. Should the public demo accept real submissions (a live Formbricks form) or synthetic only? Default: synthetic only, to avoid processing real personal data.
7. Response rate: will panel providers share invitation counts so `mart_response_rate` can exist?
8. Pricing and support model for clients (setup fee, monthly operation): affects how much automation P6 needs.
9. Does each client's DPO treat smoking habits as health data in every study (this brief assumes yes), and which consent wording do they approve?
10. Belgian samples: is a Dutch-language version needed for Flanders? That needs a Dutch spaCy model and theme seeds.

### 11.4 What to cut first (in order)

1. Soda Core: dbt tests plus singular tests cover the gates.
2. CSV/Excel upload endpoint: load files with a CLI command instead.
3. Google Forms integration: Formbricks + LimeSurvey already prove multi-source.
4. BERTopic exploratory report (already optional).
5. Custom health app UI: replace with a Grafana dashboard on `meta` tables, keep alerting in Dagster.
6. Panel-profile import and `dim_panelist`: keep in-survey screener answers only.
7. Nightly quality rescoring: use static thresholds.
8. Point-in-time recovery, `pgaudit`, subject-access export.

Never cut: signature verification, idempotent ingestion, the age and consent gate, quarantine with reasons, pseudonymization, erasure, the accounting test, the replay test.

## 12A. Coding skills

You already have strong SQL, Python and BI; the gaps that matter most are dbt incremental internals, Dagster sensors and resources, Postgres roles, and webhook security. Learn each skill just before the phase that first needs it, not up front.

| Skill | Concrete topics | Why it matters here | First phase | Level |
| --- | --- | --- | --- | --- |
| Python core | Type hints, dataclasses vs Pydantic, context managers, generators for batch reads, `pathlib`, error hierarchies | Every service and asset; strict typing catches config bugs early | P0 | Must |
| Python packaging | `uv` workspaces, `pyproject.toml`, entry points for CLIs (`pipeline config validate`), lockfiles | Monorepo with 8 packages sharing `pipeline_common` | P0 | Must |
| FastAPI | Raw request body access (`await request.body()`) for signatures, dependencies, exception handlers, lifespan events, background vs synchronous writes, `TestClient` | Signature must be computed on raw bytes before parsing; fast 202 responses | P1 | Must |
| Pydantic v2 | Models, validators (`field_validator`, `model_validator`), discriminated unions per source, `pydantic-settings` with `_FILE` secrets, JSON Schema export | Payload envelopes, survey config, settings | P1 | Must |
| Postgres access from Python | `psycopg` 3 (sync + `psycopg_pool`), parameterized queries, `COPY` for bulk, transactions, `ON CONFLICT` | Idempotent inserts, erasure transactions, pulls | P1 | Must |
| SQLAlchemy / Alembic | Alembic migrations with `op.execute` raw SQL, offline mode, downgrade discipline | Versioned DDL for `raw`, `meta`, `privacy`, `audit` | P0 | Must |
| Advanced SQL | Window functions (`row_number`, `lead` for SCD2 ranges), CTE chains, `jsonb_each`, `jsonb_path_query`, `filter (where ...)` aggregates, `generate_series`, conditional aggregation for pivots, `date_trunc` with time zones | Latest-version selection, SCD2, long-to-wide marts, funnels | P1 | Must |
| dbt incremental | `is_incremental()`, `unique_key`, `delete+insert` vs `merge`, `on_schema_change`, lookback windows, `--full-refresh` | 15-minute builds that stay correct under late and duplicate data | P1 | Must |
| dbt Jinja and macros | `run_query` at compile time, `adapter.dispatch`, loops generating columns, `var`, `env_var`, custom generic tests | `pivot_survey`, `suppress_small_cells`, rule macros | P3 | Must |
| dbt tests and docs | Generic and singular tests, `severity` and `warn_if`/`error_if`, `store_failures`, `dbt_utils`, `dbt_expectations`, `dbt docs generate` | Quality gates and the docs site in the portfolio | P1 | Must |
| SCD2 modelling | Validity ranges, half-open intervals, point-in-time joins, why not dbt snapshots here | `dim_question` and answer-to-version joins | P3 | Must |
| Dagster | Assets, `@dbt_assets` from `dagster-dbt`, resources, sensors with cursors, run queue tag limits, schedules, asset checks, `Definitions`, run config, testing assets in-process | Orchestration of every step; debounced sensor | P1 | Must |
| Postgres administration | JSONB indexing (GIN, when not to), BRIN, `EXPLAIN (ANALYZE, BUFFERS)`, roles and `GRANT`/`ALTER DEFAULT PRIVILEGES`, `pg_dump`/`pg_restore`, `pg_stat_statements`, partitioning basics | Least privilege, performance, backups | P0 (roles), P2 (tuning) | Must |
| Docker and Compose | Multi-stage builds, healthchecks, `depends_on: condition`, named volumes, secrets, profiles, resource limits, image digests | One-command demo and client deployment | P0 | Must |
| Git and CI | Branching, Conventional Commits, GitHub Actions with service containers, caching `uv`, matrix jobs, artifacts, required checks | Green main, nightly E2E, release tags | P0 | Must |
| Cryptography basics (applied) | HMAC vs plain hash, why salted SHA is not enough for emails, constant-time compare, key length, rotation | Webhook verification and pseudonymization | P1 | Must |
| Superset | Database connections, datasets (physical vs virtual), metrics in datasets, native filters, cache settings, RBAC roles, export/import of dashboards (ZIP/YAML), `superset_config.py` | Dashboards as code, `bi_ro` connection | P1 | Must |
| Presidio and spaCy | `AnalyzerEngine` with an `NlpEngineProvider` for FR+EN, custom `PatternRecognizer`, `AnonymizerEngine` operators, score thresholds | Free-text redaction | P2 | Must |
| Testing tools | pytest fixtures and parametrization, Hypothesis property tests, Locust, factory functions for payloads | Contract, E2E, load tests | P0 | Must |
| Data generation | `Faker` (fr\_FR, fr\_BE, en\_GB locales), seeded randomness, distributions (beta for liking skew), scenario timelines, injected under-18 and no-consent responses | Messy but reproducible demo data with ground truth | P0 | Must |
| API clients | `httpx` with retries and timeouts, JSON-RPC for LimeSurvey RemoteControl, Google API client with service accounts, pagination cursors | Pull connectors and reconciliation | P3 | Must |
| Google Apps Script | Installable triggers, `UrlFetchApp`, `Utilities.computeHmacSha256Signature`, Script Properties, retry with backoff | Google Forms push | P3 | Nice |
| NLP in Python | `sentence-transformers`, Hugging Face `transformers` pipelines on CPU, batching, model caching, `lingua` | Nightly sentiment and themes | P4 | Must (P4) |
| Light frontend | Jinja2 templates, HTMX (`hx-get`, polling), semantic HTML, a small CSS framework (Pico.css), Chart.js | Health app without a JS build | P5 | Must (P5) |
| Caddy | Reverse proxy, automatic HTTPS, `basic_auth`, request body limits, headers | Edge security | P0 | Nice |
| Observability libs | `structlog`, log correlation ids, Dagster event metadata | Debuggable runs without leaking PII | P1 | Nice |
| Security tooling | `pip-audit`, Trivy, `gitleaks`, `sops` + `age` | Supply chain and secrets hygiene | P6 | Nice |

## 12B. Implementation skills

These are design and domain skills: knowing what to build and why, independent of syntax. The first four decide whether the pipeline is trustworthy; the last two decide whether anyone buys it.

| Skill | Concrete topics | Why it matters here | First phase | Level |
| --- | --- | --- | --- | --- |
| Requirements and schema design | Grain-first modelling (state the grain of every table), Kimball facts and dimensions, long vs wide trade-offs, writing acceptance criteria as tests | Long `fact_answer` with stable keys is the core idea of the project | P0 | Must |
| Idempotent pipeline design | Deterministic keys, dedupe keys, upserts, at-least-once delivery, exactly-once effects, overlap windows, replay from an immutable log | Webhooks arrive twice, out of order and late; numbers must not change on replay | P1 | Must |
| Schema evolution and data contracts | Versioned schemas, backward and forward compatibility, contract tests, drift detection, effective dating | Surveys change mid-field; sources change payloads | P1 (contracts), P3 (evolution) | Must |
| Data quality engineering | Rule taxonomy (structural vs semantic vs statistical), block vs warn, quarantine design, accounting tests, precision/recall of detectors | "Never silently drop" and defensible quality flags | P2 | Must |
| Privacy engineering | Pseudonymization vs anonymization, HMAC key management, data minimization, retention automation, erasure propagation, suppression lists, privacy in backups | GDPR context; a selling point for EU clients | P2 | Must |
| Regulated-research compliance | Tobacco advertising bans (Loi Évin), GDPR art. 9 explicit consent, minors, DPIA structure, ICC/ESOMAR code, separating research from marketing | The demo subject is regulated; mistakes here sink the project | P2 | Must |
| Observability and alerting | Freshness and volume SLIs, baselines by hour-of-week, alert fatigue (dedupe, re-notify, auto-resolve), dead-man switches, "who watches the watcher" | Silent webhook failures are the most likely real-world incident | P5 (design from P1) | Must |
| Survey methodology | 9-point hedonic scale, purchase-intent top-2-box, JAR scales and penalty analysis, incidence and field disposition, monadic designs and quotas, straightlining, speeding, non-response bias, minimum base sizes; NPS/CSAT/CES as secondary types | Correct metrics and honest caveats on dashboards | P1 | Must |
| Product-test analysis | Benchmark comparisons, significance tests between products (t-test on means, z-test on proportions), reading penalty analysis, sample-source effects, base-size rules | The research marts analysts actually use | P4 | Must |
| NLP basics for free text | Language detection on short text, sentiment model limits (sarcasm, mixed sentiment), embedding similarity, taxonomy design, evaluation with a labelled set (precision, recall, F1) | Themes and sentiment that a marketer can trust | P4 | Must (P4) |
| Operational design | Runbooks, backup/restore drills, RPO/RTO, failure-mode analysis, upgrade procedures | Client-readiness | P5 | Must |
| Technical writing | ADRs (MADR), READMEs that start with a result, diagrams that carry the argument, plain-language metric definitions | Reviewers judge the project by its docs first | P0 | Must |
| Demo and portfolio storytelling | Problem → constraint → decision → evidence; timed demo scripts; showing failure and recovery, not only happy paths | Converts the project into interviews and clients | P6 | Must |
| Estimation and scoping | Task breakdown under 8 h, buffers, cut lists, tracking actual vs estimate | Part-time solo work stalls without it | P0 | Must |
| Licensing awareness | Apache 2.0 vs AGPL vs model licenses; what "open source only" means when reselling | You plan to sell deployments | P4 | Nice |

## 12C. Review skills and checklists

A phase passes review only when every item in the relevant checklists is true; there is no partial pass. Run the checklists yourself with a 24-hour gap after writing the code, and copy them into the phase's PR description so the evidence (test names, screenshots, query output) sits next to each tick.

Which checklists apply: code, SQL/dbt and data quality at every phase; security and privacy from P2; performance at P1, P4 and P6; documentation at every phase; client-readiness at P6.

### Code review (Python)

- [ ] CI green: ruff, mypy strict, pytest, coverage gate met.
- [ ] Every external input (payload, YAML, file, API response) is parsed by a Pydantic model before use.
- [ ] No secret, payload body, identifier or free text in any log call (grep `log.` lines in the diff).
- [ ] All DB writes use parameters; no f-string SQL.
- [ ] Every insert path is idempotent and has a test that runs it twice.
- [ ] Timeouts and bounded retries on every network call.
- [ ] Functions under \~40 lines, names say what they do, no dead code or commented-out blocks.
- [ ] A regression test exists for every bug fixed in this PR.

### SQL / dbt review

- [ ] Each new model states its grain in YAML, and a `unique` test on that grain passes.
- [ ] Incremental models: correct `unique_key`, overlap window present, and the model gives identical results under `--full-refresh` (compared).
- [ ] Joins checked for fan-out: row count before and after each join is explained.
- [ ] Point-in-time joins use half-open intervals (`>= valid_from and < valid_to`).
- [ ] No `select *` past staging; no `now()` inside models.
- [ ] Means, top-2-box shares, penalties and incidence are computed from counts and sums, never averaged across rows.
- [ ] `dbt docs` shows descriptions for every model and every column in `core` and `marts`.
- [ ] Compiled SQL read once for the hardest model in the PR.

### Data-quality review

- [ ] Accounting test passes: every raw event has exactly one outcome.
- [ ] Quarantine counts by rule are plausible against generator ground truth (difference explained).
- [ ] Flag precision and recall meet SC5 on the latest nightly E2E.
- [ ] Five random accepted responses traced by hand from raw JSON to the wide mart row.
- [ ] Five random quarantined records read; each reason is correct and actionable.
- [ ] Dashboard totals match an independent SQL query on `core` for one day and one product.

### Security review

- [ ] Every webhook route rejects missing, invalid and stale signatures (tests named).
- [ ] Receiver fails closed when a secret file is missing.
- [ ] Body size limits and rate limits active (tests named).
- [ ] Each service connects with its own role; `bi_ro` and `health_ro` cannot read `raw` or `privacy` (tests named).
- [ ] Dagster UI, Superset admin and health app are not reachable without auth from the internet.
- [ ] `pip-audit` and Trivy show no unresolved high or critical findings; exceptions documented.
- [ ] `gitleaks` clean on full history.

### Privacy / GDPR review

- [ ] PII scan of `core` and `marts` returns zero hits.
- [ ] SC13 and SC14 pass; no under-18 or no-consent row in any layer; `meta.purged_response_count` matches ground truth.
- [ ] No `health_quitting` or unclassified comment visible verbatim in any dashboard (5 dashboards checked).
- [ ] Every field in every survey YAML is classified (question, hidden, PII, ignore); no open `R010` on PII-looking names (email, phone, name, address).
- [ ] Erasure E2E passes; verification query and audit row present; Superset cache invalidated.
- [ ] Retention job ran in the test environment and tokenized raw rows older than the threshold.
- [ ] Alerts, logs and Slack messages contain no respondent data (sample of 20 checked).
- [ ] `docs/privacy.md` matches the actual data flows (diff against the architecture diagram).

### Performance review

- [ ] Receiver p99 and throughput meet 9.5 under Locust.
- [ ] `transform_15min` under 4 min on the nightly dataset; slowest 3 models listed with `EXPLAIN` notes.
- [ ] Full rebuild time recorded and within target.
- [ ] RAM peak measured with `docker stats` during the nightly job.

### Documentation review

- [ ] README quickstart executed verbatim on a clean machine.
- [ ] Every new decision has an ADR; superseded ADRs are marked.
- [ ] Runbook has an entry for every alert rule.
- [ ] Diagrams match the code (service names, schemas, tables).
- [ ] No TODOs or placeholders in published docs.

### Client-readiness review (P6)

- [ ] A new survey onboarded by following only `docs/onboarding-a-survey.md`.
- [ ] Restore drill done in under 2 h with matching checksums.
- [ ] All secrets rotatable by following the runbook; rotation tested once.
- [ ] Upgrade procedure tested from the previous tag with data preserved.
- [ ] License inventory complete for code dependencies and NLP models; nothing blocks resale.
- [ ] Case study numbers come from recorded test runs, not estimates.
- [ ] A person outside the project ran the demo and could explain what the health page means.

### Using AI assistants responsibly in review

Use AI assistants to draft code, tests, docs and first-pass reviews; never let them be the only reviewer of anything in the "verify manually" column.

| Fine to delegate, then skim | Verify manually, every time |
| --- | --- |
| Boilerplate (Pydantic models, Compose files, dbt YAML) | Signature verification code: compare to the provider's documented algorithm line by line, and test with a real signed request |
| First drafts of tests and fixtures | That tests fail when the code is broken (mutate one line and rerun) |
| SQL refactors with unchanged results | Incremental logic, SCD2 joins and dedupe: check results against a full refresh and hand-traced rows |
| Docs prose and ADR structure | Every library API, flag and version the assistant mentions: confirm in official docs (assistants invent parameters) |
| Review summaries of a diff | Anything touching PII, keys, erasure, grants, retention or the age and consent gate |
| Explaining unfamiliar code | Metric formulas (liking means, top-2-box, JAR penalties, incidence, suppression) against a spreadsheet calculation |

Rules: never paste real client data, secrets or payloads into an assistant; give it synthetic fixtures. Ask it for failure cases and edge cases explicitly. Keep a short `docs/ai-usage.md` noting where assistants were used, which helps when a client asks.

## 13. First 10 tasks

These ten tasks cover P0 and the start of P1, about 28 hours or three weeks. Do them in order; each ends with a commit on `main` and a green CI.

- [x] **1. Create the repo skeleton (2 h).** `uv init` workspace, `packages/pipeline_common`, ruff, mypy, pytest, pre-commit, `.gitignore` including `secrets/*` except `*.example`, MIT or Apache-2.0 license, README stub. Done when `uv run pytest` passes on an empty test.
- [x] **2. Write ADR-001 and ADR-002 (1 h).** Stack choice and single Postgres with schema/role separation, copying the reasoning from section 2. Done when both are in `docs/adr/`.
- [x] **3. Compose the core services (4 h).** Postgres 17, Dagster webserver + daemon + code location, Superset 6.1, Caddy; healthchecks; secrets as files; `make up` / `make down`. Done when all containers report healthy from a clean clone.
- [x] **4. Alembic baseline (3 h).** Schemas `raw`, `meta`, `privacy`, `audit`; tables `raw.response_event`, `raw.ingest_batch`, `meta.pipeline_run`, `meta.ingest_rejection`; `db/roles.sql` with `ingest_rw`, `transform_rw`, `bi_ro`. Done when a test proves `bi_ro` cannot read `raw`.
- [x] **5. CI workflow (2 h).** GitHub Actions: ruff, mypy, pytest with a Postgres service container, `docker compose config`. Done when a PR shows four green checks.
- [x] **6. Record Formbricks fixtures (2 h).** Self-host Formbricks locally (pinned image), build the product-test survey (consent, age band, smoker type, liking, JAR, purchase intent, comment), create a webhook to a request bin or a temporary endpoint, save `responseCreated`, `responseUpdated`, `responseFinished` bodies and headers into `tests/contract/fixtures/formbricks/`. Done when fixtures include the `webhook-signature` header and you have confirmed whether answers are cumulative.
- [x] **7. Generator v0 (3 h).** `apps/generator`: Formbricks-shaped payloads for `cig_product_test_q1`, FR/EN, realistic hedonic skew (beta distribution), 3 fictional blind-coded products, 2 sample sources, quota cells, `--count`, `--rate`, `--seed`, `--defects screener` (under-18 and no-consent responses, off until the gate lands in P2), ground-truth JSONL output, signs requests with the test secret. Done when it can POST 100 signed events to a URL.
- [x] **8. Receiver with signature verification (5 h).** `POST /hooks/{instance}`: raw-body Standard Webhooks verification, timestamp tolerance, 512 KB limit, `dedupe_key`, `INSERT ... ON CONFLICT DO NOTHING`, 202; 401 path writes `meta.ingest_rejection`. Done when contract tests pass against the fixtures, including bad signature, stale timestamp and oversized body.
- [x] **9. Idempotency test (2 h).** Generator sends 1,000 events with 15% duplicates; restart the receiver once mid-run. Done when `raw.response_event` holds exactly the expected distinct `dedupe_key`s.
- [x] **10. First dbt models and a manual run (4 h).** dbt project with env-var profiles; `stg_formbricks__events`, `stg_answers_long`, `int_response_latest`, `fact_answer` with PK tests; run by hand. Done when `select count(*)` on `fact_answer` matches the generator's ground truth for the `overall_liking` question.

After task 10, continue with the P1 table in section 6: Dagster dbt assets and the debounced sensor come next, then the Superset dashboard.
