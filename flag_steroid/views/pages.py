"""HTML views: Debugger (SSE), identity timeline, /why card, experiments + health page, doctor. Jinja + htmx, no build step."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from .. import db, doctor
from ..checks import runner
from ..insights import value_change, why

router = APIRouter()
T = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))
T.env.filters["ts"] = lambda d: d.strftime("%H:%M:%S") if isinstance(d, datetime) else (d or "")
T.env.filters["dt"] = lambda d: d.strftime("%Y-%m-%d %H:%M:%S") if isinstance(d, datetime) else (d or "")
T.env.globals["ladder"] = why.ladder
T.env.globals["loads"] = lambda v: v if isinstance(v, (dict, list)) else json.loads(v or "null")


async def _envs() -> list[dict]:
    return await db.fetch_all("select id, name, api_key from fs_environment order by id")


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    return T.TemplateResponse(request, name, ctx)


def card_html(ev: dict) -> str:
    """One debugger card; also used by the SSE stream (same template, same data → the stream shows what the page shows)."""
    return T.get_template("_card.html").render(ev=ev)


@router.get("/", response_class=HTMLResponse)
async def debugger(request: Request, env: int = 0, q: str = "") -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    recent = await db.fetch_all("select identity, received_at, traits, segments, flags from identity_event where environment_id = :e and (:q = '' or identity ilike '%' || :q || '%') "
                                "order by received_at desc limit 30", e=env, q=q)
    return render(request, "debugger.html", envs=envs, env=env, q=q, recent=recent, page="debugger")


@router.get("/identity/{identifier}", response_class=HTMLResponse)
async def identity(request: Request, identifier: str, env: int = 0, at: str | None = None) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    at_dt = datetime.fromisoformat(at) if at else None
    events = await db.fetch_all("select id, received_at, traits, segments, flags from identity_event where environment_id = :e and identity = :i order by received_at", e=env, i=identifier)
    state = next((e for e in reversed(events) if not at_dt or e["received_at"] <= at_dt), events[-1] if events else None)
    changes = await value_change.timeline(env, identifier)
    return render(request, "identity.html", envs=envs, env=env, identifier=identifier, events=events, state=state, at=at, changes=changes, page="debugger")


@router.get("/why")
async def why_card(request: Request, env: int, identifier: str, feature: str, format: str = ""):
    c = await why.card(env, identifier, feature)
    accept = request.headers.get("accept", "")
    if c is None:
        msg = f"no evaluation of {feature} seen for {identifier} in environment {env} (only remote evaluation via /identities/ reaches the webhook)"
        return JSONResponse({"error": msg}, status_code=404) if format == "json" else PlainTextResponse(msg, status_code=404)
    if format == "json" or (format == "" and "application/json" in accept and "text/html" not in accept):
        return JSONResponse(json.loads(json.dumps(c, default=str)))
    if format == "text":
        return PlainTextResponse(why.card_text(c))
    return render(request, "why.html", envs=await _envs(), env=env, c=c, text=why.card_text(c), page="debugger")


@router.get("/experiments", response_class=HTMLResponse)
async def experiments(request: Request) -> HTMLResponse:
    rows = await db.fetch_all("select x.id, x.name, x.status, x.started_at, f.name as feature, e.name as env, "
                              "(select status from check_run c where c.experiment_id = x.id order by ran_at desc limit 1) as last_status, "
                              "(select ran_at from check_run c where c.experiment_id = x.id order by ran_at desc limit 1) as last_run "
                              "from fs_experiment x join fs_feature f on f.id = x.feature_id join fs_environment e on e.id = x.environment_id order by x.id")
    return render(request, "experiments.html", envs=await _envs(), rows=rows, page="experiments")


@router.get("/experiments/{exp_id}", response_class=HTMLResponse)
async def experiment(request: Request, exp_id: int, run: int = 1) -> HTMLResponse:
    if run:
        report = await runner.run(exp_id)
    else:
        row = await db.fetch_one("select report from check_run where experiment_id = :x order by ran_at desc limit 1", x=exp_id)
        report = (row["report"] if isinstance(row["report"], dict) else json.loads(row["report"])) if row else await runner.run(exp_id)
    return render(request, "experiment.html", envs=await _envs(), r=report, page="experiments")


@router.get("/experiments/{exp_id}/report.json")
async def experiment_json(exp_id: int) -> JSONResponse:
    return JSONResponse(json.loads(json.dumps(await runner.run(exp_id), default=str)))


@router.get("/doctor", response_class=HTMLResponse)
async def doctor_page(request: Request, format: str = ""):
    rows = await doctor.run()
    if format == "json":
        return JSONResponse([asdict(r) for r in rows])
    return render(request, "doctor.html", envs=await _envs(), rows=rows, page="doctor")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> HTMLResponse:
    from ..config import settings as cfg
    from ..ingest import writer

    s = cfg()
    meta = {r["key"]: r["value"] for r in await db.fetch_all("select key, value from steroid_meta")}
    info = {"flagsmith api": s.flagsmith_api_url, "steroid public url": s.steroid_public_url, "auth": "master api key" if s.flagsmith_master_api_key else ("demo token" if s.credentials().get("token") else "none"),
            "flagsmith db": "configured" if s.flagsmith_database_url else "not set", "slack target": "set" if (meta.get("slack_webhook_url") or __import__("os").environ.get("STEROID_SLACK_WEBHOOK_URL")) else "none",
            "last sync": meta.get("last_sync", "never"), "ingest queue": writer.queue.qsize(), "identity retention days": s.steroid_identity_retention_days}
    return render(request, "settings.html", envs=await _envs(), info=info, page="settings")
