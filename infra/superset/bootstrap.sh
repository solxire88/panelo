#!/usr/bin/env bash
# Runs in the superset-init container after `superset init`. Connects Superset to the warehouse as the
# read-only bi_ro role and imports the dashboards from infra/superset/assets/. Safe to run again: the
# connection, datasets, charts and dashboards are all overwritten by uuid, so an edited chart and a rotated
# password are picked up. (`superset import-dashboards` overwrites the dashboards only: it leaves charts,
# datasets and the connection as they were first imported.)
set -euo pipefail

ASSETS="${ASSETS:-/app/bi/superset/assets}"

# The assets in git carry a masked password; the real bi_ro password is put in here, in memory only (read from
# the secret file, never written back to the repo).
/app/.venv/bin/python - "$ASSETS" <<'PY'
import sys
from pathlib import Path
from urllib.parse import quote_plus

from flask import g
from superset.app import create_app

assets = Path(sys.argv[1])
password = quote_plus(Path("/run/secrets/bi_ro_password").read_text(encoding="utf-8").strip())
contents = {}
for path in sorted(assets.rglob("*.yaml")):
    content = path.read_text(encoding="utf-8")
    if path.parent.name == "databases":
        if "XXXXXXXXXX" not in content:
            raise SystemExit(f"{path}: expected a masked password in the committed asset")
        content = content.replace("XXXXXXXXXX", password)
    contents[str(path.relative_to(assets))] = content

with create_app().app_context():
    from superset import security_manager
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    g.user = security_manager.find_user(username="admin")
    ImportAssetsCommand(contents).run()
PY
echo "bootstrap: warehouse connection (bi_ro) and dashboards imported"
