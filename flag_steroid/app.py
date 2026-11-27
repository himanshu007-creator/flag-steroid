"""FastAPI app. Lifespan: schema, ingest writer, config sync. Routes: /healthz, /ingest/*, /doctor, /stream/identity."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from sse_starlette import EventSourceResponse
from starlette.middleware.gzip import GZipMiddleware

from . import db, doctor
from .ai.routes import router as ai_router
from .guard.routes import router as guard_router
from .ingest import bus, writer
from .ingest.webhooks import router as ingest_router
from .sync import poller
from .views import pages

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


async def _guard_loop() -> None:
    from .guard import rules
    from .notify import slack

    while True:
        await asyncio.sleep(300)
        try:
            events = await rules.propagation_lag()
            await rules.record(events)
            for e in events:
                await slack.post({"text": e.text})
        except Exception:
            logging.getLogger("steroid.guard").exception("propagation-lag guard failed")


async def _autobootstrap() -> None:
    """Wire Flagsmith on first boot so a container deploy needs no CLI step.

    bootstrap.run() is idempotent (wire_webhooks checks for an existing webhook before creating one), but we
    still record a marker so a restart loop cannot hammer the Admin API. Runs only when credentials exist.
    """
    log = logging.getLogger("steroid.bootstrap")
    await asyncio.sleep(3)  # let the schema and the first sync settle
    try:
        from .bootstrap import run as bootstrap_run
        from .config import settings

        s = settings()
        if not (s.flagsmith_master_api_key or s.credentials().get("token")):
            log.info("no Flagsmith credentials yet; skipping auto-bootstrap (see /setup)")
            return
        done = await db.fetch_one("select value from steroid_meta where key = 'bootstrapped'")
        if done:
            return
        await bootstrap_run(demo=False, env_filter=None, print_sql=False, skip_verify=True)
        await db.execute("insert into steroid_meta (key, value) values ('bootstrapped', :v) "
                         "on conflict (key) do update set value = excluded.value", v=datetime.now(UTC).isoformat())
        log.info("auto-bootstrap complete: webhooks and warehouse wired")
    except Exception:
        log.exception("auto-bootstrap failed; run `steroid bootstrap` or see /setup")


# The same MCP tools `steroid mcp` serves on stdio, reachable on the deployed container at /mcp.
# Built before the app so the lifespan below can start its session manager; without that the
# streamable transport raises "Task group is not initialized" on the first request.
try:
    from .mcp_server import http_app as _mcp_http

    _MCP = _mcp_http()
except Exception:  # pragma: no cover - MCP is optional; the UI must still boot without it
    _MCP = None
    logging.getLogger("steroid").warning("MCP transport unavailable", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.apply_schema()
    await writer.init_seq()
    from .insights import aggregates

    n = await aggregates.backfill_if_empty()
    if n:
        logging.getLogger("steroid").info("backfilled flag_eval_hourly: %d rows", n)
    tasks = [asyncio.create_task(writer.run()), asyncio.create_task(poller.run()), asyncio.create_task(_guard_loop()),
             asyncio.create_task(_autobootstrap())]
    try:
        if _MCP is not None:
            async with _MCP.router.lifespan_context(_MCP):
                yield
        else:
            yield
    finally:
        for t in tasks:
            t.cancel()


app = FastAPI(title="flag-steroid", lifespan=lifespan)
app.include_router(ingest_router)
app.include_router(pages.router)
app.include_router(guard_router)
app.include_router(ai_router)
_static = StaticFiles(directory=str(Path(__file__).parent / "views" / "static"))
app.mount("/static", GZipMiddleware(_static, minimum_size=1024), name="static")

if _MCP is not None:
    app.mount("/mcp", _MCP)


@app.exception_handler(404)
async def not_found(request, exc):
    """HTML 404 for page requests; JSON keeps its shape for the API and webhook callers."""
    from starlette.responses import JSONResponse

    if "text/html" not in request.headers.get("accept", ""):
        return JSONResponse({"detail": "not found"}, status_code=404)
    resp = await pages.render(request, "404.html", page="")
    resp.status_code = 404
    return resp


@app.get("/healthz")
async def healthz() -> dict:
    row = await db.fetch_one("select count(*) as n from identity_event")
    return {"ok": True, "identity_events": row["n"] if row else 0, "queue": writer.queue.qsize()}


@app.get("/doctor")
async def doctor_json() -> list[dict]:
    return [asdict(r) for r in await doctor.run()]


@app.get("/stream/identity")
async def stream_identity(request: Request, env: int = 0, format: str = "json") -> EventSourceResponse:
    """One SSE stream per page; `format=html` renders the same card partial the Debugger page uses (htmx sse-swap)."""
    q = bus.subscribe(env)

    async def gen():
        try:
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    continue
                if format == "html" and ev["type"] == "identity":
                    ev = {**ev, "environment_id": ev.get("environment_id", env)}
                    yield {"event": "identity", "data": pages.card_html(ev)}
                else:
                    yield {"event": ev["type"], "data": json.dumps(ev)}
        finally:
            bus.unsubscribe(env, q)

    return EventSourceResponse(gen(), headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})
