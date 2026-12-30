# One image for dagster-code, dagster-webserver and dagster-daemon: they differ only in their command,
# and sharing the image means they can never run different code. Build context is the repo root.
FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.13.6 \
 && useradd --uid 1000 --create-home dagster \
 && mkdir -p /app /opt/dagster/home /opt/dagster/storage \
 && chown -R dagster:dagster /app /opt/dagster

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    DAGSTER_HOME=/opt/dagster/home \
    SODA_CORE_TELEMETRY_ENABLED=false \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
USER dagster

# Dependencies first (cached until a pyproject or the lockfile changes), then the source.
COPY --chown=dagster pyproject.toml uv.lock ./
COPY --chown=dagster packages/pipeline_common/pyproject.toml packages/pipeline_common/README.md packages/pipeline_common/
COPY --chown=dagster apps/orchestration/pyproject.toml apps/orchestration/README.md apps/orchestration/
COPY --chown=dagster apps/generator/pyproject.toml apps/generator/README.md apps/generator/
COPY --chown=dagster apps/receiver/pyproject.toml apps/receiver/README.md apps/receiver/
COPY --chown=dagster packages/privacy/pyproject.toml packages/privacy/README.md packages/privacy/
COPY --chown=dagster packages/connectors/pyproject.toml packages/connectors/README.md packages/connectors/
COPY --chown=dagster apps/health/pyproject.toml apps/health/README.md apps/health/
RUN --mount=type=cache,target=/home/dagster/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --no-install-workspace --package orchestration

COPY --chown=dagster packages/pipeline_common/src packages/pipeline_common/src
COPY --chown=dagster packages/privacy/src packages/privacy/src
COPY --chown=dagster packages/connectors/src packages/connectors/src
COPY --chown=dagster apps/orchestration/src apps/orchestration/src
RUN --mount=type=cache,target=/home/dagster/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --package orchestration

# The dbt project, and its manifest built now (parse reads the project, it never connects to a database).
# At run time the code location reads this manifest; dbt writes its run artifacts under /app/transform.
COPY --chown=dagster transform transform
COPY --chown=dagster quality quality
COPY --chown=dagster config/sources config/sources
ENV DBT_PROJECT_DIR=/app/transform \
    SOURCES_DIR=/app/config/sources \
    SECRETS_DIR=/run/secrets \
    DBT_LOG_PATH=/tmp/dbt-logs \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false
RUN DBT_PASSWORD=build-time-only dbt parse --project-dir /app/transform --profiles-dir /app/transform \
    --target-path /app/transform/target --no-use-colors

COPY --chown=dagster infra/deploy/dagster/dagster.yaml infra/deploy/dagster/workspace.yaml /opt/dagster/home/
COPY --chown=root --chmod=755 infra/deploy/scripts/with-secrets.sh /usr/local/bin/with-secrets.sh

ENTRYPOINT ["/usr/local/bin/with-secrets.sh"]
