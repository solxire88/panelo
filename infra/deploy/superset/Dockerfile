# The official image has no Postgres driver. Add it to the image's virtualenv (/app/.venv); nothing else changes.
FROM apache/superset:6.1.0

USER root
RUN uv pip install --python /app/.venv/bin/python --no-cache "psycopg2-binary>=2.9,<3"
# Panelo identity, served by Superset itself: logo, favicon, fonts (SIL OFL, licences next to them).
COPY apps/health/src/health/static/fonts /app/superset/static/assets/panelo/fonts
COPY apps/health/src/health/static/fonts.css apps/health/src/health/static/logo.svg \
     apps/health/src/health/static/logo-dark.svg apps/health/src/health/static/mark.svg \
     apps/health/src/health/static/favicon.svg /app/superset/static/assets/panelo/
COPY infra/superset/brand/head_custom_extra.html /app/superset/templates/head_custom_extra.html
USER superset
