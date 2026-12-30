# One-shot image that applies Alembic migrations (db/). Only pipeline-common's dependencies
# (alembic, sqlalchemy, psycopg2), so it stays small and builds fast. Build context is the repo root.
FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.13.6 \
 && useradd --uid 1000 --create-home migrate \
 && mkdir -p /app && chown migrate:migrate /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
USER migrate

COPY --chown=migrate pyproject.toml uv.lock ./
COPY --chown=migrate packages/pipeline_common/pyproject.toml packages/pipeline_common/README.md packages/pipeline_common/
COPY --chown=migrate apps/orchestration/pyproject.toml apps/orchestration/README.md apps/orchestration/
COPY --chown=migrate apps/generator/pyproject.toml apps/generator/README.md apps/generator/
COPY --chown=migrate apps/receiver/pyproject.toml apps/receiver/README.md apps/receiver/
COPY --chown=migrate packages/privacy/pyproject.toml packages/privacy/README.md packages/privacy/
COPY --chown=migrate packages/connectors/pyproject.toml packages/connectors/README.md packages/connectors/
COPY --chown=migrate apps/health/pyproject.toml apps/health/README.md apps/health/
RUN --mount=type=cache,target=/home/migrate/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --no-install-workspace --package pipeline-common

# The package itself (the `pipeline` command used by config-load), then the migrations.
COPY --chown=migrate packages/pipeline_common/src packages/pipeline_common/src
RUN --mount=type=cache,target=/home/migrate/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --package pipeline-common

COPY --chown=migrate db db
ENTRYPOINT ["alembic", "-c", "/app/db/alembic.ini"]
CMD ["upgrade", "head"]
