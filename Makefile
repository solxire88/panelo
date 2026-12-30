.DEFAULT_GOAL := help
COMPOSE ?= docker compose

.PHONY: help secrets up down reset logs ps config lint test e2e-idempotency demo backup restore dbt replay config-validate config-schema drift load-config superset-assets

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

secrets: ## Create any missing secret file in secrets/ (never overwrites)
	@bash infra/deploy/scripts/gen-secrets.sh

up: secrets ## Build and start every service; returns when all are healthy (or fails after 5 min)
	$(COMPOSE) up -d --build --wait --wait-timeout 300
	@$(COMPOSE) ps

down: ## Stop and remove containers (data volumes are kept)
	$(COMPOSE) down

reset: ## Stop everything and DELETE all data volumes (asks first)
	@read -r -p "This deletes the database and all Dagster state. Type 'reset' to continue: " a; \
	  [ "$$a" = "reset" ] && $(COMPOSE) down -v || echo "aborted"

logs: ## Follow logs; limit to one service with SERVICE=postgres
	$(COMPOSE) logs -f --tail=100 $(SERVICE)

ps: ## Show service status
	$(COMPOSE) ps

config: secrets ## Validate docker-compose.yml
	$(COMPOSE) config -q

lint: ## ruff + mypy
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

test: ## pytest
	uv run pytest

e2e-idempotency: ## With the stack up: 1,000 events + 15% repeats, receiver restarted mid-run, no loss or dupes
	@bash infra/deploy/scripts/e2e-idempotency.sh

dbt: ## With the stack up: dbt build as transform_rw (ARGS="run --select fact_answer" to change it)
	@cd transform && DBT_PASSWORD="$$(cat ../secrets/transform_rw_password)" uv run dbt $(or $(ARGS),build)

replay: ## With the stack up (Dagster stopped): rebuild all dbt tables from raw and compare checksums (SC4)
	@DB_PASSWORD_FILE=secrets/transform_rw_password DBT_PASSWORD="$$(cat secrets/transform_rw_password)" \
	  DBT_PROFILES_DIR=transform uv run pipeline replay

demo: ## Stack up plus 90 days of synthetic responses (all invented)
	@bash infra/deploy/scripts/demo.sh

backup: ## With the stack up: dump the databases and the erasure ledger into backups/
	@bash infra/deploy/scripts/backup.sh

restore: ## Restore a backup: make restore FROM=backups/<timestamp> (replaces the databases)
	@test -n "$(FROM)" || { echo "usage: make restore FROM=backups/<timestamp>"; exit 1; }
	@read -r -p "This REPLACES the databases with $(FROM). Type 'restore' to continue: " a; \
	  [ "$$a" = "restore" ] && bash infra/deploy/scripts/restore.sh $(FROM) $(LEDGER) || echo "aborted"

config-validate: ## Check every survey file in config/surveys (no database needed)
	@uv run pipeline config validate

config-schema: ## Regenerate config/schema/survey.schema.json from the models
	@uv run pipeline config schema

drift: ## With the stack up: list fields that arrive but no survey file maps
	@DB_PASSWORD_FILE=secrets/transform_rw_password uv run pipeline drift

load-config: ## With the stack up: validate and load survey configs into the meta tables
	@DB_PASSWORD_FILE=secrets/transform_rw_password uv run pipeline config load

superset-assets: ## Regenerate infra/superset/assets from metrics.yml and build_assets.py
	@uv run python infra/superset/build_assets.py
