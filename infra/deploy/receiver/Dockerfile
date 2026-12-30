# The webhook receiver. Only the receiver's dependencies (fastapi, uvicorn, psycopg2, openpyxl and the
# source-config model of pipeline-common); build context is
# the repo root. The other workspace members' pyproject files are copied only so `uv sync --frozen`
# can read the whole workspace.
FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.13.6 \
 && useradd --uid 1000 --create-home receiver \
 && mkdir -p /app && chown receiver:receiver /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
USER receiver

COPY --chown=receiver pyproject.toml uv.lock ./
COPY --chown=receiver packages/pipeline_common/pyproject.toml packages/pipeline_common/README.md packages/pipeline_common/
COPY --chown=receiver apps/orchestration/pyproject.toml apps/orchestration/README.md apps/orchestration/
COPY --chown=receiver apps/generator/pyproject.toml apps/generator/README.md apps/generator/
COPY --chown=receiver apps/receiver/pyproject.toml apps/receiver/README.md apps/receiver/
COPY --chown=receiver packages/privacy/pyproject.toml packages/privacy/README.md packages/privacy/
COPY --chown=receiver packages/connectors/pyproject.toml packages/connectors/README.md packages/connectors/
COPY --chown=receiver apps/health/pyproject.toml apps/health/README.md apps/health/
RUN --mount=type=cache,target=/home/receiver/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --no-install-workspace --package receiver

COPY --chown=receiver apps/receiver/src apps/receiver/src
COPY --chown=receiver packages/pipeline_common/src packages/pipeline_common/src
COPY --chown=receiver config/sources config/sources
RUN --mount=type=cache,target=/home/receiver/.cache/uv,uid=1000 \
    uv sync --frozen --no-dev --package receiver

# One worker: the rate limiter is per process. Our own request log line replaces uvicorn's access log
# (which would repeat every path); bodies and secrets are never logged.
CMD ["uvicorn", "receiver.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--no-access-log", "--log-level", "info"]
