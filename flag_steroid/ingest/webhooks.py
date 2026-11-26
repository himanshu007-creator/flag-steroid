"""POST /ingest/identity and POST /ingest/flagsmith. Never 5xx, never slow: read bytes, check HMAC, enqueue, 202."""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..config import settings
from . import writer
from .verify import signature_ok

router = APIRouter(prefix="/ingest")
log = logging.getLogger("steroid.ingest")


@router.post("/identity")
async def identity(request: Request) -> JSONResponse:
    return await _accept("identity", request)


@router.post("/flagsmith")
async def flagsmith(request: Request) -> JSONResponse:
    return await _accept("org", request)


async def _accept(kind: str, request: Request) -> JSONResponse:
    try:
        body = await request.body()
        ok = signature_ok(settings().webhook_secret, body, request.headers.get("x-flagsmith-signature"))
        item = writer.Item(kind, datetime.now(UTC), writer.next_seq(), body,
                           {k: v for k, v in request.headers.items() if k in ("content-type", "user-agent", "x-flagsmith-signature")}, ok)
        try:
            writer.queue.put_nowait(item)
        except Exception:  # queue full: persist synchronously rather than drop
            await writer.write([item])
        if ok is False:
            return JSONResponse({"ok": False, "error": "bad signature"}, status_code=401)
        return JSONResponse({"ok": True, "seq": item.seq}, status_code=202)
    except Exception:  # a 5xx here would make Flagsmith retry/slow down; log and swallow
        log.exception("ingest %s failed", kind)
        return JSONResponse({"ok": False}, status_code=202)
