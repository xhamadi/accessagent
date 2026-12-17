"""FastAPI app: scan API, live progress (Server-Sent Events), reports and the web UI."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from accessagent import __version__
from accessagent.config import Settings

from .manager import RateLimitedError, ScanManager, ScanRejectedError, ScanRunner, default_runner
from .storage import ScanRecord, ScanStore

SCAN_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
STATIC = files("accessagent.api") / "static"

UI_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
# The report has inline CSS and no scripts at all.
REPORT_CSP = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self'"
)
SSE_KEEPALIVE_SECONDS = 15

logger = logging.getLogger(__name__)


class ScanRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    max_pages: int | None = Field(default=None, ge=1, le=1000)
    fix: bool = True
    use_llm: bool = True


class ScanView(BaseModel):
    scan: ScanRecord
    result: dict[str, Any] | None = None


def client_key(request: Request, settings: Settings) -> str:
    """The key per-client limits are counted under: the client's IPv4 address or IPv6 /56."""
    socket_address = request.client.host if request.client else "unknown"
    address = socket_address
    entries = [e.strip() for e in request.headers.get("x-forwarded-for", "").split(",")]
    entries = [e for e in entries if e]
    if settings.trust_proxy_headers:
        # Each trusted proxy appends the address it saw; the client controls everything
        # before that. With N trusted proxies, the N-th entry from the end is the client.
        hops = settings.trusted_proxy_hops
        if len(entries) >= hops:
            address = entries[-hops]
    key = limit_key(address)
    # For the deployment check in docs/DEPLOY.md (section 4). DEBUG only: it contains addresses.
    logger.debug(
        "Client address check: socket=%s x-forwarded-for=%s trusted=%s hops=%d limit key=%s",
        socket_address,
        entries,
        settings.trust_proxy_headers,
        settings.trusted_proxy_hops,
        key,
    )
    return key


IPV6_LIMIT_PREFIX = 56


def limit_key(address: str) -> str:
    """Group addresses one user is likely to control.

    ISPs usually give a home customer a whole IPv6 /56 (256 /64 networks), so IPv6 clients are
    grouped by /56; IPv4-mapped IPv6 addresses count as the IPv4 address.
    """
    try:
        ip = ipaddress.ip_address(address.strip("[]"))
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/{IPV6_LIMIT_PREFIX}", strict=False))
    return str(ip)


def create_app(settings: Settings | None = None, *, runner: ScanRunner = default_runner) -> FastAPI:
    settings = settings or Settings()
    store = ScanStore(settings.database_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.manager = ScanManager(settings, store, runner=runner)
        await asyncio.to_thread(app.state.manager.prune_old_scans)
        yield
        await app.state.manager.shutdown()

    app = FastAPI(
        title="AccessAgent",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.store = store

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if not request.url.path.startswith("/api/docs"):
            response.headers.setdefault("Content-Security-Policy", UI_CSP)
        return response

    def manager() -> ScanManager:
        return app.state.manager

    def get_record(scan_id: str) -> ScanRecord:
        if not SCAN_ID.match(scan_id):
            raise HTTPException(404, "Scan not found")
        record = store.get(scan_id)
        if record is None:
            raise HTTPException(404, "Scan not found")
        return record

    @app.get("/", include_in_schema=False)
    async def index() -> HTMLResponse:
        return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"))

    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/config")
    async def public_config() -> dict[str, Any]:
        """Limits the UI shows (never secrets)."""
        return {
            "max_pages": settings.max_pages_per_scan,
            "llm_available": settings.api_allow_llm and settings.llm_enabled,
            "scans_per_hour": settings.api_scans_per_hour_per_ip,
            "llm_calls_left_today": manager().llm_calls_left_today(),
        }

    @app.post("/api/scans", status_code=202)
    async def start_scan(body: ScanRequest, request: Request) -> ScanRecord:
        try:
            return await manager().start(
                body.url,
                client=client_key(request, settings),
                max_pages=body.max_pages,
                fix=body.fix,
                use_llm=body.use_llm,
            )
        except ScanRejectedError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RateLimitedError as exc:
            raise HTTPException(
                429, str(exc), headers={"Retry-After": str(exc.retry_after)}
            ) from exc

    @app.get("/api/scans")
    async def list_scans(limit: int = 50) -> list[ScanRecord]:
        return store.list(min(max(limit, 1), 200))

    @app.get("/api/scans/{scan_id}")
    async def get_scan(scan_id: str) -> ScanView:
        record = get_record(scan_id)
        result = manager().load_result(scan_id) if record.status == "done" else None
        return ScanView(scan=record, result=result.model_dump(mode="json") if result else None)

    @app.get("/api/scans/{scan_id}/events")
    async def scan_events(scan_id: str, request: Request) -> StreamingResponse:
        record = get_record(scan_id)
        last_id = request.headers.get("last-event-id", "")
        start = int(last_id) + 1 if last_id.isdigit() else 0
        return StreamingResponse(
            _event_stream(manager(), record, start, request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/scans/{scan_id}/report.html")
    async def report_html(scan_id: str, download: bool = False) -> FileResponse:
        get_record(scan_id)
        path = manager().scan_dir(scan_id) / "report.html"
        if not path.is_file():
            raise HTTPException(404, "Report not ready")
        headers = {"Content-Security-Policy": REPORT_CSP}
        filename = f"accessagent-report-{scan_id}.html" if download else None
        return FileResponse(
            path,
            media_type="text/html",
            headers=headers,
            filename=filename,
            content_disposition_type="attachment" if download else "inline",
        )

    @app.get("/api/scans/{scan_id}/report.json")
    async def report_json(scan_id: str) -> FileResponse:
        get_record(scan_id)
        path = manager().scan_dir(scan_id) / "result.json"
        if not path.is_file():
            raise HTTPException(404, "Result not ready")
        return FileResponse(
            path, media_type="application/json", filename=f"accessagent-{scan_id}.json"
        )

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
        )

    return app


async def _event_stream(
    manager: ScanManager, record: ScanRecord, start: int, request: Request
) -> AsyncIterator[str]:
    """SSE: replay the scan's events from ``start``, then follow live until it ends."""
    log = manager.events.get(record.id)
    if log is None:  # finished before this server process started
        final = (
            {"type": "done"}
            if record.status == "done"
            else {"type": "failed", "error": record.error}
        )
        yield _sse(0, final)
        return
    index = start
    while True:
        log.changed.clear()  # before reading, so no event can slip in unnoticed
        while index < len(log.events):
            yield _sse(index, log.events[index])
            index += 1
        if log.finished:
            return
        if await request.is_disconnected():
            return
        try:
            await asyncio.wait_for(log.changed.wait(), SSE_KEEPALIVE_SECONDS)
        except TimeoutError:
            yield ": keep-alive\n\n"


def _sse(index: int, event: dict[str, Any]) -> str:
    return f"id: {index}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
