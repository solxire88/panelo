"""privacy-admin: file and run erasure requests from the command line.

    printf '%s' "$PANELIST_ID" | privacy-admin erase        # file a request; the id is read from stdin

The identifier is read from standard input on purpose: an argument would sit in the shell history and in
the process list. Only its HMAC is stored, and only the request id and due date are printed.
Connection: DB_HOST, DB_PORT, DB_NAME, DB_USER (default privacy_admin), DB_PASSWORD_FILE; the pseudonymization
key: HMAC_KEY_FILE (default /run/secrets/hmac_key_v1).
"""

import argparse
import os
import sys

from pipeline_common.db import engine_from_env
from privacy.erasure import request_erasure, run_pending_erasures, verify_due
from privacy.pseudonym import KeyProblem, load_hmac_key


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="privacy-admin")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("erase", help="file an erasure request for the panelist id given on stdin")
    sub.add_parser(
        "run-erasures", help="run the open erasure requests and verify the finished ones"
    )
    args = parser.parse_args(argv)

    try:
        key = load_hmac_key(os.environ.get("HMAC_KEY_FILE", "/run/secrets/hmac_key_v1"))
    except KeyProblem as problem:
        print(f"cannot start: {problem}", file=sys.stderr)
        return 1
    engine = engine_from_env({**os.environ, "DB_USER": os.environ.get("DB_USER", "privacy_admin")})

    if args.command == "erase":
        identifier = sys.stdin.read().strip()
        if not identifier:
            print("give the panelist id on standard input", file=sys.stderr)
            return 2
        request_id = request_erasure(engine, key, identifier)
        print(
            f"erasure request {request_id} filed; it runs with the next erasure job (due within 30 days)"
        )
        return 0

    reports = run_pending_erasures(engine, key)
    verified = verify_due(engine)
    for report in reports:
        print(f"request {report.request_id}: {report.status}, {report.responses} response(s)")
    print(f"{len(reports)} request(s) run, {len(verified)} verified")
    return 0
