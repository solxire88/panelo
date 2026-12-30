"""Tiny webhook sink that records every request exactly as received.

Standard Webhooks signs the RAW body, so the body is stored as the exact string that arrived
(UTF-8), next to all headers. Each request becomes one JSON file in the output directory:
    {"received_at": ..., "method": ..., "path": ..., "headers": {...}, "body": "<exact text>",
     "body_sha256": "<hex>"}
Standard library only. Usage: python capture.py [port] [output_dir]
"""

import hashlib
import json
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "captured")
OUT.mkdir(parents=True, exist_ok=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        record = {
            "received_at": datetime.now(UTC).isoformat(),
            "method": self.command,
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": raw.decode("utf-8"),
            "body_sha256": hashlib.sha256(raw).hexdigest(),
        }
        index = len(list(OUT.glob("*.json"))) + 1
        (OUT / f"{index:03d}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        print(f"captured #{index} {self.path} {len(raw)} bytes", flush=True)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_: object) -> None:  # keep stdout for captures only
        pass


HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()  # noqa: S104 (inside a throwaway container)
