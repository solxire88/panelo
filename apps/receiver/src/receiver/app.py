"""The receiver: POST /hooks/{instance}, POST /upload/{instance} and GET /healthz.

Order of checks, cheapest first, so a flood of junk costs little:
rate limit (429) -> instance known (404) -> size cap (413) -> secret readable, else fail
closed (503) -> signature and timestamp (401) -> envelope (400) -> insert (202, or 503 when the
database is down).
Every refusal after the instance is known writes a row to meta.ingest_rejection (counts and hashes
only, never the body). Request bodies and secrets never reach the logs.
"""

import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from pipeline_common.config.models import ConfigError
from pipeline_common.config.sources import SourceConfig, load_sources
from receiver.ratelimit import RateLimiter
from receiver.settings import Settings
from receiver.store import (
    NewEvent,
    NewRejection,
    PostgresStore,
    Store,
    StoreUnavailable,
    sha256_bytes,
)
from receiver.upload import check_type, parse_file
from receiver.verify import (
    Rejected,
    parse_formbricks_envelope,
    parse_google_forms,
    verify_google_forms,
    verify_standard_webhooks,
)

log = logging.getLogger("receiver")


def _configure_logging() -> None:
    """uvicorn only configures its own loggers, so give ours a handler (once)."""
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    log.setLevel(logging.INFO)


SURVEY_ID = re.compile(r"^[A-Za-z0-9_-]{1,120}$")


class TooLarge(Exception):  # noqa: N818
    def __init__(self, size: int) -> None:
        super().__init__(size)
        self.size = size


# Only these request headers are kept in raw.response_event.http_headers (never the signature).
HEADER_ALLOWLIST = ("webhook-id", "webhook-timestamp", "content-type", "user-agent")
MAX_PATH_CHARS = 200


def create_app(
    settings: Settings | None = None,
    store: Store | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    _configure_logging()
    settings = settings or Settings.from_env()
    store = store or PostgresStore(settings)
    limiter = RateLimiter(settings.rate_per_second)
    app = FastAPI(title="survey receiver", docs_url=None, redoc_url=None, openapi_url=None)

    def reject(
        request: Request,
        rejected: Rejected,
        *,
        body: bytes | None = None,
        declared_bytes: int | None = None,
    ) -> JSONResponse:
        row = NewRejection(
            path=request.url.path[:MAX_PATH_CHARS],
            reason=rejected.reason,
            body_sha256=sha256_bytes(body) if body is not None else None,
            body_bytes=min(len(body) if body is not None else declared_bytes or 0, 2**31 - 1),
        )
        try:
            store.insert_rejection(row)
        except StoreUnavailable:
            log.error("could not record rejection reason=%s", rejected.reason)
        return JSONResponse({"error": rejected.reason}, status_code=rejected.status)

    @app.middleware("http")
    async def request_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = uuid.uuid4().hex[:16]
        started = time.perf_counter()
        response: Response = await call_next(request)
        response.headers["x-request-id"] = request_id
        log.info(
            "request_id=%s method=%s path=%s status=%s ms=%.1f",
            request_id,
            request.method,
            request.url.path[:MAX_PATH_CHARS],
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        return response

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        problems = []
        for instance, system in settings.sources.items():
            if system != "file" and not Path(settings.secret_path(instance)).is_file():
                problems.append(f"secret_missing:{instance}")
        try:
            await run_in_threadpool(store.ping)
        except StoreUnavailable:
            problems.append("database_unavailable")
        return JSONResponse(
            {"ok": not problems, "problems": problems}, status_code=503 if problems else 200
        )

    async def read_body(request: Request, limit: int) -> bytes:
        """The body, or Rejected(413) as soon as it is larger than `limit`."""
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            raise TooLarge(int(declared))
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise TooLarge(size)
            chunks.append(chunk)
        return b"".join(chunks)

    def file_source(instance: str) -> SourceConfig:
        try:
            source = load_sources(settings.sources_dir).get(instance)
        except ConfigError:
            source = None
            log.error("config/sources is invalid: using defaults for %s", instance)
        return source or SourceConfig(instance=instance, system="file")

    def store_file(instance: str, survey_id: str, body: bytes, extension: str) -> dict[str, int]:
        parsed = parse_file(body, extension, file_source(instance), survey_id)
        batch = str(uuid.uuid4())
        store.start_batch(batch, "file", instance, survey_id)
        inserted = 0
        for row in parsed.rows:
            content = json.dumps(row.payload, ensure_ascii=False).encode()
            event_id = f"{survey_id}:{row.response_id}:{row.content_hash}"
            inserted += store.insert_event(
                NewEvent(
                    source_system="file",
                    source_instance=instance,
                    source_survey_id=survey_id,
                    source_response_id=row.response_id,
                    source_event_id=event_id,
                    event_type="file_row",
                    source_event_at=row.submitted_at,
                    payload=row.payload,
                    payload_sha256=sha256_bytes(content),
                    http_headers={},
                    channel="upload",
                    signature_status="not_applicable",
                    batch_id=batch,
                )
            )
        store.finish_batch(batch, len(parsed.rows), inserted)
        return {"rows": len(parsed.rows), "inserted": inserted, "skipped": parsed.skipped}

    @app.post("/upload/{instance}", status_code=202)
    async def upload(
        instance: str, request: Request, survey_id: str, filename: str
    ) -> JSONResponse:
        """One CSV or XLSX file as the request body. Authentication is Caddy's basic auth."""
        if settings.sources.get(instance) != "file":
            return JSONResponse({"error": "unknown_instance"}, status_code=404)
        if not limiter.allow(instance):
            return JSONResponse(
                {"error": "rate_limited"}, status_code=429, headers={"retry-after": "1"}
            )
        if not SURVEY_ID.match(survey_id):
            return JSONResponse({"error": "bad_survey_id"}, status_code=400)
        try:
            extension = check_type(filename, request.headers.get("content-type", ""))
            body = await read_body(request, settings.max_upload_bytes)
            summary = await run_in_threadpool(store_file, instance, survey_id, body, extension)
        except TooLarge as large:
            return await run_in_threadpool(
                reject, request, Rejected(413, "body_too_large"), declared_bytes=large.size
            )
        except Rejected as rejected:
            return await run_in_threadpool(reject, request, rejected)
        except StoreUnavailable:
            log.error("database unavailable during an upload: answering 503, send the file again")
            return JSONResponse({"error": "database_unavailable"}, status_code=503)
        return JSONResponse(summary, status_code=202)

    @app.post("/hooks/{instance}", status_code=202)
    async def hook(instance: str, request: Request) -> JSONResponse:
        system = settings.sources.get(instance)
        if system not in ("formbricks", "google_forms"):
            return JSONResponse({"error": "unknown_instance"}, status_code=404)
        if not limiter.allow(instance):
            return JSONResponse(
                {"error": "rate_limited"}, status_code=429, headers={"retry-after": "1"}
            )

        try:
            body = await read_body(request, settings.max_body_bytes)
        except TooLarge as large:
            return await run_in_threadpool(
                reject, request, Rejected(413, "body_too_large"), declared_bytes=large.size
            )

        try:
            secret = Path(settings.secret_path(instance)).read_text(encoding="utf-8").strip()
            if not secret:
                raise OSError("empty secret file")
        except OSError:
            log.error(
                "secret for %s is missing or empty: refusing every request (fail closed)", instance
            )
            return JSONResponse({"error": "secret_unavailable"}, status_code=503)

        try:
            if system == "google_forms":
                verify_google_forms(
                    secret,
                    request.headers,
                    body,
                    now=clock(),
                    tolerance_seconds=settings.timestamp_tolerance_seconds,
                )
                webhook_id = ""  # the payload carries its own eventId
            else:
                webhook_id = verify_standard_webhooks(
                    secret,
                    request.headers,
                    body,
                    now=clock(),
                    tolerance_seconds=settings.timestamp_tolerance_seconds,
                )
        except Rejected as rejected:
            return await run_in_threadpool(reject, request, rejected, body=body)
        except ValueError:  # the secret file itself is not whsec_<base64>
            log.error("secret for %s is malformed: refusing every request (fail closed)", instance)
            return JSONResponse({"error": "secret_unavailable"}, status_code=503)

        try:
            if system == "google_forms":
                submission = parse_google_forms(body)
                envelope, webhook_id = submission.envelope, submission.event_id
            else:
                envelope = parse_formbricks_envelope(body)
        except Rejected as rejected:
            return await run_in_threadpool(reject, request, rejected, body=body)

        event = NewEvent(
            source_system=settings.sources[instance],
            source_instance=instance,
            source_survey_id=envelope.survey_id,
            source_response_id=envelope.response_id,
            source_event_id=webhook_id,
            event_type=envelope.event_type,
            source_event_at=envelope.event_at,
            payload=envelope.payload,
            payload_sha256=sha256_bytes(body),
            http_headers={k: request.headers[k] for k in HEADER_ALLOWLIST if k in request.headers},
        )
        try:
            stored = await run_in_threadpool(store.insert_event, event)
        except StoreUnavailable:
            log.error("database unavailable: answering 503 so the source retries")
            return JSONResponse({"error": "database_unavailable"}, status_code=503)
        return JSONResponse({"status": "accepted" if stored else "duplicate"}, status_code=202)

    return app
