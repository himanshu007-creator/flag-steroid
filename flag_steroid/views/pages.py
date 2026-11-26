"""HTML views: Debugger (SSE), identity timeline, /why card, experiments + health page, doctor. Jinja + htmx, no build step."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from .. import db, doctor
from ..checks import runner
from ..insights import value_change, why
from . import links

router = APIRouter()
T = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))
T.env.filters["ts"] = lambda d: d.strftime("%H:%M:%S") if isinstance(d, datetime) else (d or "")
T.env.filters["dt"] = lambda d: d.strftime("%Y-%m-%d %H:%M:%S") if isinstance(d, datetime) else (d or "")
T.env.globals["ladder"] = why.ladder
T.env.globals["loads"] = lambda v: v if isinstance(v, (dict, list)) else json.loads(v or "null")


async def _envs() -> list[dict]:
    return await db.fetch_all("select id, name, api_key from fs_environment order by id")


async def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("stack", await _stack())
    ctx.setdefault("fs_ui", links.ui())
    return T.TemplateResponse(request, name, ctx)


def card_html(ev: dict) -> str:
    """One live row; the SSE stream renders the same partial the Live page renders."""
    return T.get_template("_row.html").render(ev=ev, env=ev.get("environment_id", 0))


async def _stack() -> dict:
    """Header status pill: webhook traffic age + last sync, no API calls (cheap on every page)."""
    t = await db.fetch_one("select max(received_at) as t from identity_event")
    age = (datetime.now(UTC) - t["t"]).total_seconds() if t and t["t"] else None
    if age is None:
        return {"status": "WARN", "label": "no evaluations yet", "detail": "run steroid doctor"}
    if age < 300:
        return {"status": "PASS", "label": "flowing", "detail": f"last evaluation {int(age)} s ago"}
    return {"status": "WARN", "label": f"quiet {int(age // 60)} min", "detail": "no identity evaluation recently"}


@router.get("/", response_class=HTMLResponse)
async def overview(request: Request) -> HTMLResponse:
    s = {}
    s["evals"] = (await db.fetch_one("select count(*) as n from identity_event where received_at > now() - interval '24 hours'"))["n"]
    s["identities"] = (await db.fetch_one("select count(distinct identity) as n from identity_event where received_at > now() - interval '24 hours'"))["n"]
    s["flips"] = (await db.fetch_one("select count(*) as n from identity_value_change where changed_at > now() - interval '24 hours'"))["n"]
    s["exps"] = (await db.fetch_one("select count(*) as n from fs_experiment"))["n"]
    s["failing"] = (await db.fetch_one("select count(*) as n from (select distinct on (experiment_id) status from check_run order by experiment_id, ran_at desc) l where status = 'FAIL'"))["n"]
    rows = await doctor.run()
    keep = ("Flagsmith API + auth", "task processor", "identity webhooks", "organisation (audit) webhook", "identity webhook traffic (24h)", "Flagsmith DB · events table")
    stack_rows = [r for r in rows if r.name in keep]
    return await render(request, "overview.html", s=s, stack_rows=stack_rows, page="overview")


@router.get("/live", response_class=HTMLResponse)
async def live(request: Request, env: int = 0, q: str = "") -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    recent = await db.fetch_all("select identity, received_at, traits, segments, flags from identity_event where environment_id = :e and (:q = '' or identity ilike '%' || :q || '%') "
                                "order by received_at desc limit 30", e=env, q=q)
    return await render(request, "live.html", envs=envs, env=env, q=q, recent=recent, page="live")


@router.get("/identities", response_class=HTMLResponse)
async def identities(request: Request, env: int = 0) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    flips = await db.fetch_all("select identity, feature, old_value, new_value, cause, changed_at from identity_value_change where env_id = :e order by changed_at desc limit 20", e=env)
    active = await db.fetch_all("select identity, count(*) as n, max(received_at) as last from identity_event where environment_id = :e and received_at > now() - interval '24 hours' "
                                "group by identity order by n desc, last desc limit 15", e=env)
    return await render(request, "identities.html", envs=envs, env=env, flips=flips, active=active, page="identities")


@router.get("/identity/go")
async def identity_go(identifier: str, env: int = 0):
    from fastapi.responses import RedirectResponse

    return RedirectResponse(f"/identity/{identifier.strip()}?env={env}", status_code=303)


@router.get("/identity/{identifier}", response_class=HTMLResponse)
async def identity(request: Request, identifier: str, env: int = 0, at: str | None = None) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    at_dt = datetime.fromisoformat(at) if at else None
    events = await db.fetch_all("select id, received_at, traits, segments, flags from identity_event where environment_id = :e and identity = :i order by received_at", e=env, i=identifier)
    state = next((e for e in reversed(events) if not at_dt or e["received_at"] <= at_dt), events[-1] if events else None)
    changes = await value_change.timeline(env, identifier)
    e = next((x for x in envs if x["id"] == env), None)
    proj = (await db.fetch_one("select project_id from fs_environment where id = :e", e=env) or {}).get("project_id")
    return await render(request, "identity.html", envs=envs, env=env, identifier=identifier, events=events, state=state, at=at, changes=changes, page="identities",
                        fs_link=links.identities(proj, e["api_key"] if e else None))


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
    f = await db.fetch_one("select f.id, e.project_id from fs_feature f join fs_environment e on e.project_id = f.project_id where e.id = :e and f.name = :n", e=env, n=feature)
    return await render(request, "why.html", envs=await _envs(), env=env, c=c, text=why.card_text(c), page="identities",
                        fs_link=links.feature(f["project_id"] if f else None, c.get("env_key"), f["id"] if f else None))


@router.get("/experiments", response_class=HTMLResponse)
async def experiments(request: Request) -> HTMLResponse:
    rows = await db.fetch_all("select x.id, x.name, x.status, x.started_at, f.name as feature, e.name as env, l.status as last_status, l.ran_at as last_run, l.report "
                              "from fs_experiment x join fs_feature f on f.id = x.feature_id join fs_environment e on e.id = x.environment_id "
                              "left join lateral (select status, ran_at, report from check_run c where c.experiment_id = x.id order by ran_at desc limit 1) l on true order by x.id")
    for r in rows:
        rep = r["report"] if isinstance(r["report"], dict) or r["report"] is None else json.loads(r["report"])
        r["checks"] = [{"name": c["name"], "status": c["status"]} for c in (rep or {}).get("checks", [])]
    return await render(request, "experiments.html", envs=await _envs(), rows=rows, page="experiments")


@router.get("/experiments/{exp_id}", response_class=HTMLResponse)
async def experiment(request: Request, exp_id: int, run: int = 1) -> HTMLResponse:
    if run:
        report = await runner.run(exp_id)
    else:
        row = await db.fetch_one("select report from check_run where experiment_id = :x order by ran_at desc limit 1", x=exp_id)
        report = (row["report"] if isinstance(row["report"], dict) else json.loads(row["report"])) if row else await runner.run(exp_id)
    x = await db.fetch_one("select x.environment_id, e.api_key, e.project_id from fs_experiment x join fs_environment e on e.id = x.environment_id where x.id = :i", i=exp_id)
    return await render(request, "experiment.html", envs=await _envs(), r=report, page="experiments", fs_link=links.experiment(x["project_id"], x["api_key"], exp_id) if x else "#")


@router.get("/experiments/{exp_id}/report.json")
async def experiment_json(exp_id: int) -> JSONResponse:
    return JSONResponse(json.loads(json.dumps(await runner.run(exp_id), default=str)))


@router.get("/doctor", response_class=HTMLResponse)
async def doctor_page(request: Request, format: str = ""):
    rows = await doctor.run()
    if format == "json":
        return JSONResponse([asdict(r) for r in rows])
    return await render(request, "doctor.html", envs=await _envs(), rows=rows, page="doctor")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> HTMLResponse:
    from ..config import settings as cfg
    from ..ingest import writer

    s = cfg()
    meta = {r["key"]: r["value"] for r in await db.fetch_all("select key, value from steroid_meta")}
    info = {"flagsmith api": s.flagsmith_api_url, "steroid public url": s.steroid_public_url, "auth": "master api key" if s.flagsmith_master_api_key else ("demo token" if s.credentials().get("token") else "none"),
            "flagsmith db": "configured" if s.flagsmith_database_url else "not set", "slack target": "set" if (meta.get("slack_webhook_url") or __import__("os").environ.get("STEROID_SLACK_WEBHOOK_URL")) else "none",
            "last sync": meta.get("last_sync", "never"), "ingest queue": writer.queue.qsize(), "identity retention days": s.steroid_identity_retention_days}
    return await render(request, "settings.html", envs=await _envs(), info=info, page="settings")
