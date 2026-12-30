# The read-only health app. Build context is the repo root.
FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.13.6 \
 && useradd --uid 1000 --create-home health \
 && mkdir -p /app && chown health:health /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
USER health

COPY --chown=health pyproject.toml uv.lock ./
COPY --chown=health packages/pipeline_common/pyproject.toml packages/pipeline_common/README.md packages/pipeline_common/
COPY --chown=health apps/orchestration/pyproject.toml apps/orchestration/README.md apps/orchestration/
COPY --chown=health apps/generator/pyproject.toml apps/generator/README.md apps/generator/
COPY --chown=health apps/receiver/pyproject.toml apps/receiver/README.md apps/receiver/
COPY --chown=health packages/privacy/pyproject.toml packages/privacy/README.md packages/privacy/
COPY --chown=health packages/connectors/pyproject.toml packages/connectors/README.md packages/connectors/
COPY --chown=health apps/health/pyproject.toml apps/health/README.md apps/health/
RUN --mount=type=cache,target=/home/health/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --no-install-workspace --package health

COPY --chown=health apps/health/src apps/health/src
RUN --mount=type=cache,target=/home/health/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --package health

CMD ["uvicorn", "health.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
