"""FastAPI app. Lifespan: schema, ingest writer, config sync. Routes: /healthz, /ingest/*, /doctor, /stream/identity."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, Request
from sse_starlette import EventSourceResponse

from . import db, doctor
from .ingest import bus, writer
from .ingest.webhooks import router as ingest_router
from .sync import poller

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.apply_schema()
    await writer.init_seq()
    tasks = [asyncio.create_task(writer.run()), asyncio.create_task(poller.run())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="flag-steroid", lifespan=lifespan)
app.include_router(ingest_router)


@app.get("/healthz")
async def healthz() -> dict:
    row = await db.fetch_one("select count(*) as n from identity_event")
    return {"ok": True, "identity_events": row["n"] if row else 0, "queue": writer.queue.qsize()}


@app.get("/doctor")
async def doctor_json() -> list[dict]:
    return [asdict(r) for r in await doctor.run()]


@app.get("/stream/identity")
async def stream_identity(request: Request, env: int = 0) -> EventSourceResponse:
    q = bus.subscribe(env)

    async def gen():
        try:
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    continue
                yield {"event": ev["type"], "data": json.dumps(ev)}
        finally:
            bus.unsubscribe(env, q)

    return EventSourceResponse(gen(), headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})
