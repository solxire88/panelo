"""Run the receiver as a real HTTP server for end-to-end tests: `python receiver_server.py <port>`.

Settings come from the environment (see receiver.settings). The database connection logs in with
DB_USER and the password file given, then drops to the insert-only `ingest_rw` role for every
statement (SET LOCAL ROLE), so the test exercises exactly that role's privileges without needing its
real password. Only used by tests.
"""

import sys

import uvicorn

from receiver.app import create_app
from receiver.settings import Settings
from receiver.store import PostgresStore

settings = Settings.from_env()
app = create_app(settings, PostgresStore(settings, set_role="ingest_rw"))
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
