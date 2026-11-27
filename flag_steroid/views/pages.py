"""HTML views: Debugger (SSE), identity timeline, /why card, experiments + health page, doctor. Jinja + htmx, no build step."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from .. import db, doctor
from ..checks import runner
from ..insights import aggregates, value_change, why
from ..insights import segments as seg_insights
from . import links

try:
    import pyfiglet

    WORDMARK = pyfiglet.figlet_format("flag-steroid", font="ansi_shadow", width=200).rstrip()
except Exception:  # pragma: no cover
    WORDMARK = "flag-steroid"

router = APIRouter()
T = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

# Sidebar: (group, key, label, href, icon, one-line answer). Breadcrumb and nav render from this.
NAV = [
    ("Observe", "overview", "Overview", "/overview", "overview", "Everything at a glance"),
    ("Observe", "flags", "Flags", "/flags", "flags", "What is on, for whom, right now"),
    ("Observe", "live", "Live", "/live", "live", "Evaluations as they happen"),
    ("Observe", "identities", "Identities", "/identities", "identities", "Why did this user flip?"),
    ("Observe", "segments", "Segments", "/segments", "segments", "Who is actually in each segment?"),
    ("Observe", "traits", "Traits", "/traits", "traits", "What do we know about identities?"),
    ("Experiment", "experiments", "Experiments", "/experiments", "experiments", "Can I trust these results?"),
    ("Govern", "changes", "Changes", "/changes", "changes", "What changed, how risky, undo it"),
    ("Govern", "debt", "Debt", "/debt", "debt", "Which flags can I delete?"),
    ("Govern", "drift", "Drift", "/drift", "drift", "Do my environments agree?"),
    ("Govern", "guard", "Guardrail", "/guard", "guard", "Kill switch driven by your alerts"),
    ("Plan", "whatif", "What-if", "/whatif", "whatif", "Who would this rule hit?"),
    ("System", "doctor", "Doctor", "/doctor", "doctor", "Is the wiring healthy?"),
    ("System", "settings", "Settings", "/settings", "settings", "Connection, AI key, appearance"),
]
_ICONS: dict[str, str] = {}
_ICON_DIR = Path(__file__).with_name("static") / "icons"


def icon(name: str, size: int = 18, cls: str = "") -> str:
    """Inline an animated SVG icon (generativeicons.com, MIT, currentColor). Cached per process; missing icon renders nothing."""
    if name not in _ICONS:
        f = _ICON_DIR / f"{name}.svg"
        _ICONS[name] = f.read_text() if f.exists() else ""
    svg = _ICONS[name]
    return f'<span class="ico {cls}" style="width:{size}px;height:{size}px" aria-hidden="true">{svg}</span>' if svg else ""


try:
    from importlib.metadata import version as _v

    VERSION = _v("flag-steroid")
except Exception:  # pragma: no cover
    VERSION = "dev"
T.env.filters["ts"] = lambda d: d.strftime("%H:%M:%S") if isinstance(d, datetime) else (d or "")
T.env.filters["dt"] = lambda d: d.strftime("%Y-%m-%d %H:%M:%S") if isinstance(d, datetime) else (d or "")
T.env.globals["ladder"] = why.ladder
T.env.filters["int_ts"] = lambda d: int(d.timestamp()) if isinstance(d, datetime) else d
T.env.globals["loads"] = lambda v: v if isinstance(v, (dict, list)) else json.loads(v or "null")
T.env.globals["icon"] = lambda name, size=18, cls="": Markup(icon(name, size, cls))
T.env.globals["NAV"] = NAV
T.env.globals["VERSION"] = VERSION


async def _envs() -> list[dict]:
    return await db.fetch_all("select id, name, api_key from fs_environment order by id")


async def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("stack", await _stack())
    ctx.setdefault("fs_ui", links.ui())
    ctx.setdefault("envs", await _envs())
    if not ctx.get("env"):
        try:
            ctx["env"] = int(request.query_params.get("env") or 0) or (ctx["envs"][0]["id"] if ctx["envs"] else 0)
        except ValueError:
            ctx["env"] = ctx["envs"][0]["id"] if ctx["envs"] else 0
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


async def _stats() -> dict:
    s = {}
    s["evals"] = (await db.fetch_one("select count(*) as n from identity_event where received_at > now() - interval '24 hours'"))["n"]
    s["identities"] = (await db.fetch_one("select count(distinct identity) as n from identity_event where received_at > now() - interval '24 hours'"))["n"]
    s["flips"] = (await db.fetch_one("select count(*) as n from identity_value_change where changed_at > now() - interval '24 hours'"))["n"]
    return s


@router.get("/", response_class=HTMLResponse)
async def landing(request: Request) -> HTMLResponse:
    from fastapi.responses import RedirectResponse

    from ..config import settings as cfg

    c = cfg()
    if not (c.flagsmith_master_api_key or c.credentials().get("token")):
        return RedirectResponse("/setup", status_code=307)
    return await render(request, "landing.html", s=await _stats(), wordmark=WORDMARK, page="home")


@router.post("/settings/slack")
async def settings_slack(url: str = Form(""), action: str = Form("save")):
    """Set, test or clear the Slack target from the UI. The URL is the secret, so it is stored in
    steroid_meta and never rendered back; the page only ever shows whether one is set."""
    from fastapi.responses import RedirectResponse

    from ..notify import slack

    if action == "clear":
        await slack.set_target(None)
        return RedirectResponse("/settings?slack=cleared", status_code=303)
    if action == "test":
        ok = await slack.post({"text": ":satellite: test from flag-steroid — change, guard and risk notices will arrive here."})
        return RedirectResponse(f"/settings?slack={'tested' if ok else 'failed'}", status_code=303)
    url = url.strip()
    if not url.startswith("https://hooks.slack.com/"):
        return RedirectResponse("/settings?slack=badurl", status_code=303)
    await slack.set_target(url)
    ok = await slack.post({"text": ":white_check_mark: flag-steroid is now posting here."})
    return RedirectResponse(f"/settings?slack={'saved' if ok else 'savedquiet'}", status_code=303)


@router.get("/favicon.ico", include_in_schema=False)
async def favicon():
    from fastapi.responses import FileResponse

    return FileResponse(Path(__file__).with_name("static") / "favicon.ico", media_type="image/x-icon",
                        headers={"cache-control": "public, max-age=86400"})


@router.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request) -> HTMLResponse:
    """First-run page for someone who has only set environment variables on a container."""
    return await render(request, "setup.html", envs=await _envs(), page="", **await _config_view())


@router.get("/setup/status", response_class=HTMLResponse)
async def setup_status() -> HTMLResponse:
    rows = await doctor.run()
    return HTMLResponse(T.get_template("_setup_status.html").render(
        rows=rows, ok=not any(r.status == "FAIL" for r in rows), **T.env.globals))


@router.get("/overview", response_class=HTMLResponse)
async def overview(request: Request) -> HTMLResponse:
    s = await _stats()
    s["exps"] = (await db.fetch_one("select count(*) as n from fs_experiment"))["n"]
    s["failing"] = (await db.fetch_one("select count(*) as n from (select distinct on (experiment_id) status from check_run order by experiment_id, ran_at desc) l where status = 'FAIL'"))["n"]
    rows, envs = await asyncio.gather(doctor.run(), _envs())
    keep = ("Flagsmith API + auth", "task processor", "identity webhooks", "organisation (audit) webhook", "identity webhook traffic (24h)", "Flagsmith DB · events table")
    stack_rows = [r for r in rows if r.name in keep]
    env = int(request.query_params.get("env") or 0) or (envs[0]["id"] if envs else 0)
    # three health gauges: what share of flags, experiments and recent changes are in good shape
    cards = await aggregates.flag_cards(env) if env else []
    healthy = [c for c in cards if c["evals"]]  # "in use" means it actually served traffic, not its lifecycle label
    exps = await db.fetch_all("select distinct on (experiment_id) status from check_run order by experiment_id, ran_at desc")
    passing = [e for e in exps if e["status"] == "PASS"]
    quiet = (await db.fetch_one("select count(*) as n from guard_event where at > now() - interval '48 hours'"))["n"]
    recent = (await db.fetch_one("select count(*) as n from flag_change where changed_at > now() - interval '48 hours'"))["n"]
    gauges = [
        {"pct": round(100 * len(healthy) / len(cards)) if cards else 0, "label": "flags in use",
         "sub": f"{len(healthy)} of {len(cards)} evaluated in 24 h", "href": f"/flags?env={env}", "cls": "ok" if cards and len(healthy) == len(cards) else "accent"},
        {"pct": round(100 * len(passing) / len(exps)) if exps else 0, "label": "experiments trusted",
         "sub": f"{len(passing)} of {len(exps)} pass all 8 checks" if exps else "none synced", "href": "/experiments",
         "cls": "ok" if exps and len(passing) == len(exps) else "fail" if exps else ""},
        {"pct": round(100 * max(0, recent - quiet) / recent) if recent else 100, "label": "changes clean",
         "sub": f"{quiet} guard event(s) on {recent} change(s) · 48 h", "href": "/changes", "cls": "ok" if not quiet else "warn"},
    ]
    return await render(request, "overview.html", s=s, stack_rows=stack_rows, gauges=gauges, envs=envs, env=env, page="overview")


@router.get("/live", response_class=HTMLResponse)
async def live(request: Request, env: int = 0, q: str = "") -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    recent = await db.fetch_all("select identity, received_at, traits, segments, flags from identity_event where environment_id = :e and (:q = '' or identity ilike '%' || :q || '%') "
                                "order by received_at desc limit 30", e=env, q=q)
    return await render(request, "live.html", envs=envs, env=env, q=q, recent=recent, page="live")


@router.get("/live/row", response_class=HTMLResponse)
async def live_row(request: Request, identity: str, env: int, at: str = "") -> HTMLResponse:
    """Detail panel for one live evaluation; swapped into #drawer so the feed keeps streaming behind it."""
    ev = await db.fetch_one(
        "select identity, received_at, environment_id, traits, segments, flags from identity_event "
        "where environment_id = :e and identity = :i and (cast(:at as text) = '' or received_at = cast(:at as timestamptz)) "
        "order by received_at desc limit 1", e=env, i=identity, at=at)
    if not ev:
        return HTMLResponse('<div class="dhd"><h2>Gone</h2><button class="iconbtn" onclick="closeDetail()">close</button></div>'
                            '<div class="dbody"><p class="muted small">That evaluation is no longer in the retention window.</p></div>')
    return HTMLResponse(T.get_template("_eval_drawer.html").render(ev=ev, **T.env.globals))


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


@router.get("/segments", response_class=HTMLResponse)
async def segments_page(request: Request, env: int = 0) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    d = await seg_insights.reach(env)
    return await render(request, "segments.html", envs=envs, env=env, d=d,
                        overlap=seg_insights.overlap(d["segments"]), page="segments")


@router.get("/segments/{seg_id}", response_class=HTMLResponse)
async def segment_drawer(request: Request, seg_id: int, env: int = 0) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    d = await seg_insights.reach(env)
    s = next((x for x in d["segments"] if x["id"] == seg_id), None)
    if not s:
        return HTMLResponse('<div class="dhd"><h2>Not found</h2></div><div class="dbody"><p class="muted small">That segment is no longer synced.</p></div>')
    return HTMLResponse(T.get_template("_segment_drawer.html").render(
        s=s, env=env, total=d["total"], days=d["days"],
        fs_link=links.segment(d["project"], seg_id), **T.env.globals))


@router.get("/traits", response_class=HTMLResponse)
async def traits_page(request: Request, env: int = 0) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    return await render(request, "traits.html", envs=envs, env=env, rows=await seg_insights.trait_table(env), page="traits")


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
    from ..checks import context as ctxmod

    try:
        ctx = await ctxmod.load(exp_id)
        series = await aggregates.experiment_series(ctx) if ctx.started_at else None
    except Exception:  # charts are decoration; the checks are the product
        series = None
    return await render(request, "experiment.html", envs=await _envs(), r=report, series=series, page="experiments", fs_link=links.experiment(x["project_id"], x["api_key"], exp_id) if x else "#")


@router.get("/experiments/{exp_id}/report.json")
async def experiment_json(exp_id: int) -> JSONResponse:
    return JSONResponse(json.loads(json.dumps(await runner.run(exp_id), default=str)))


@router.get("/doctor", response_class=HTMLResponse)
async def doctor_page(request: Request, format: str = ""):
    rows = await doctor.run(force=True)
    if format == "json":
        return JSONResponse([asdict(r) for r in rows])
    return await render(request, "doctor.html", envs=await _envs(), rows=rows, page="doctor")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> HTMLResponse:
    return await render(request, "settings.html", envs=await _envs(), page="settings",
                        slack_msg=request.query_params.get("slack"), **await _config_view())


def _ago(iso: str | None) -> str:
    """'2 min ago' instead of a 32-character ISO timestamp, which was the widest cell on the settings page."""
    if not iso:
        return "never"
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    secs = (datetime.now(UTC) - (t if t.tzinfo else t.replace(tzinfo=UTC))).total_seconds()
    for limit, div, unit in ((90, 1, "s"), (5400, 60, "min"), (172800, 3600, "h")):
        if secs < limit:
            return f"{int(secs // div)} {unit} ago"
    return f"{int(secs // 86400)} d ago"


async def _config_view() -> dict:
    """Configuration grouped by WHERE a value is set: container environment (pre-deploy), in the app, or derived.
    Secrets are never returned, only whether they are set."""
    import os

    from ..config import settings as cfg
    from ..ingest import writer

    s = cfg()
    meta = {r["key"]: r["value"] for r in await db.fetch_all("select key, value from steroid_meta")}
    auth = "master API key" if s.flagsmith_master_api_key else ("demo token" if s.credentials().get("token") else "")
    slack = meta.get("slack_webhook_url") or os.environ.get("STEROID_SLACK_WEBHOOK_URL")

    # required=True rows are what a self-hoster must set before the container is useful.
    env_rows = [
        {"label": "Flagsmith API", "env": "FLAGSMITH_API_URL", "value": s.flagsmith_api_url, "ok": bool(s.flagsmith_api_url), "required": True,
         "hint": "where flag-steroid reads flags, segments and experiments from"},
        {"label": "Admin auth", "env": "FLAGSMITH_MASTER_API_KEY", "value": auth or "not set", "ok": bool(auth), "required": True, "secret": True,
         "hint": "without it nothing syncs, and revert, archive and the kill-switch cannot write"},
        {"label": "Public URL of flag-steroid", "env": "STEROID_PUBLIC_URL", "value": s.steroid_public_url, "ok": bool(s.steroid_public_url), "required": True,
         "hint": "what Flagsmith posts webhooks to, and the guardrail URL you hand your alerting"},
        {"label": "flag-steroid database", "env": "STEROID_DATABASE_URL", "value": "connected", "ok": True, "required": True, "secret": True,
         "hint": "its own Postgres; holds every evaluation, change and verdict"},
        {"label": "Flagsmith UI", "env": "FLAGSMITH_UI_URL", "value": links.ui() or "not set", "ok": bool(links.ui()), "required": False,
         "hint": "target of every \u201copen in Flagsmith\u201d link"},
        {"label": "Flagsmith database", "env": "FLAGSMITH_DATABASE_URL", "value": "connected" if s.flagsmith_database_url else "not set",
         "ok": bool(s.flagsmith_database_url), "required": False, "secret": True,
         "hint": "optional; without it experiment results cannot be reconciled against Flagsmith"},
        {"label": "Webhook secret", "env": "STEROID_WEBHOOK_SECRET", "value": "set" if s.webhook_secret else "generated on first run",
         "ok": bool(s.webhook_secret), "required": False, "secret": True,
         "hint": "signature verified on every incoming webhook"},
    ]
    app_rows = [
        {"label": "Slack target", "value": "set" if slack else "none", "ok": bool(slack), "how": "steroid notify add <url>, or STEROID_SLACK_WEBHOOK_URL",
         "hint": "where change, guard and risk notices are posted"},
        {"label": "Guardrail token", "value": "set", "ok": True, "how": "generated into the data volume, or STEROID_GUARD_TOKEN",
         "hint": "the secret in the URL your alerting posts to"},
        {"label": "AI key", "value": "this browser tab only", "ok": True, "how": "entered below, kept in sessionStorage",
         "hint": "optional; every AI control has a deterministic twin without it"},
    ]
    facts = {"version": VERSION, "last sync": _ago(meta.get("last_sync")), "ingest queue": writer.queue.qsize(),
             "identity retention": f"{s.steroid_identity_retention_days} days", "data directory": str(s.steroid_data_dir)}
    missing = [r for r in env_rows if not r["ok"]]
    return {"env_rows": env_rows, "app_rows": app_rows, "facts": facts, "missing": missing,
            "required_missing": [r for r in missing if r["required"]]}


@router.get("/flags", response_class=HTMLResponse)
async def flags(request: Request, env: int = 0) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    return await render(request, "flags.html", envs=envs, env=env, cards=await aggregates.flag_cards(env), page="flags")


@router.get("/flags/{feature}", response_class=HTMLResponse)
async def flag(request: Request, feature: str, env: int = 0) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    d = await aggregates.flag_detail(env, feature)
    x = [int(h.timestamp()) for h in d["hours"]]
    charts = {"vals": {"x": x, "series": [{"label": v, "color": d["colors"][v], "data": d["series"][v]} for v in d["vals"]],
                         "marks": [{"t": int(c["changed_at"].timestamp()), "label": c["changed_by"]} for c in d["changes"]]},
              "kinds": {"x": x, "height": 160, "series": [{"label": k, "color": kc, "data": d["kind_series"][k]} for k, kc in
                                                           [("default", "var(--dim)"), ("segment", "var(--info)"), ("split", "var(--amber)"), ("override", "var(--purple-soft)")]]}}
    f = await db.fetch_one("select f.id, e.project_id, e.api_key from fs_feature f join fs_environment e on e.project_id = f.project_id where e.id = :e and f.name = :n", e=env, n=feature)
    # the control card needs the current environment default and whether this env looks like production
    st = await db.fetch_one("select enabled, value, segment_overrides from fs_feature_state where environment_id = :e and feature_id = :f", e=env, f=f["id"]) if f else None
    ename = next((x["name"] for x in envs if x["id"] == env), "")
    from ..config import settings as cfg

    cs = cfg()
    control = {"state": st, "env_name": ename, "prod": any(w in ename.lower() for w in ("prod", "live")),
               "can_write": bool(cs.flagsmith_master_api_key or cs.credentials().get("token")),
               "saved": request.query_params.get("saved"), "err": request.query_params.get("err")}
    return await render(request, "flag.html", envs=envs, env=env, d=d, charts=charts, page="flags", control=control,
                        fs_link=links.feature(f["project_id"], f["api_key"], f["id"]) if f else "#")


@router.get("/changes", response_class=HTMLResponse)
async def changes(request: Request) -> HTMLResponse:
    rows = await aggregates.changes_feed()
    for c in rows:
        c["moved"] = (await db.fetch_one("select count(distinct identity) as n from identity_value_change where env_id = :e and feature = :f and cause = 'config' and changed_at > :t and changed_at <= :t + interval '1 hour'",
                                         e=c["environment_id"], f=c["feature"], t=c["changed_at"]))["n"]
    guards = await db.fetch_all("select * from guard_event where at > now() - interval '48 hours' order by at desc limit 30")
    return await render(request, "changes.html", envs=await _envs(), rows=rows, guards=guards, page="changes")


@router.get("/changes/{change_id}", response_class=HTMLResponse)
async def change_drawer(change_id: int) -> HTMLResponse:
    """Detail panel for one change: the diff, the risk breakdown and any guard that fired on it."""
    c = await db.fetch_one("select c.*, e.name as env from flag_change c left join fs_environment e on e.id = c.environment_id where c.id = :i", i=change_id)
    if not c:
        return HTMLResponse('<div class="dhd"><h2>Not found</h2></div><div class="dbody"><p class="muted small">That change is gone.</p></div>')
    c = dict(c)
    c["moved"] = (await db.fetch_one(
        "select count(distinct identity) as n from identity_value_change where env_id = :e and feature = :f "
        "and cause = 'config' and changed_at > :t and changed_at <= :t + interval '1 hour'",
        e=c["environment_id"], f=c["feature"], t=c["changed_at"]))["n"]
    guards = await db.fetch_all("select * from guard_event where change_id = :i order by at", i=change_id)
    return HTMLResponse(T.get_template("_change_drawer.html").render(c=c, guards=guards, **T.env.globals))


@router.get("/changes.csv")
async def changes_csv():
    import csv
    import io

    from fastapi.responses import PlainTextResponse

    rows = await db.fetch_all("select c.changed_at, e.name as env, c.feature, c.event_type, c.changed_by, c.previous_state->>'feature_state_value' as before_value, "
                              "(c.previous_state->>'enabled') as before_enabled, c.new_state->>'feature_state_value' as after_value, (c.new_state->>'enabled') as after_enabled, "
                              "c.new_state->'feature_segment'->'segment'->>'name' as segment, c.risk->>'score' as risk from flag_change c left join fs_environment e on e.id = c.environment_id order by c.changed_at")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["changed_at_utc", "environment", "feature", "event", "author", "before_value", "before_enabled", "after_value", "after_enabled", "segment", "risk_score"])
    for r in rows:
        w.writerow([r["changed_at"].isoformat() if r["changed_at"] else "", r["env"], r["feature"], r["event_type"], r["changed_by"], r["before_value"], r["before_enabled"], r["after_value"], r["after_enabled"], r["segment"], r["risk"]])
    return PlainTextResponse(buf.getvalue(), media_type="text/csv", headers={"content-disposition": "attachment; filename=flag-changes.csv"})


@router.post("/changes/{change_id}/revert")
async def revert(change_id: int):
    """Restore the environment default to the change's previous value/enabled via the Admin API. Scoped to env defaults on purpose."""
    from fastapi.responses import RedirectResponse

    from ..notify import slack
    from ..sync.flagsmith_api import Flagsmith

    c = await db.fetch_one("select c.*, e.api_key, e.name as env from flag_change c join fs_environment e on e.id = c.environment_id where c.id = :i", i=change_id)
    if not c:
        return RedirectResponse("/changes", status_code=303)
    prev = c["previous_state"] if isinstance(c["previous_state"], dict) else json.loads(c["previous_state"] or "{}")
    api = Flagsmith()
    try:
        states = await api.list(f"/environments/{c['api_key']}/featurestates/", feature=c["feature_id"])
        fs = next((s for s in states if s.get("feature_segment") is None and s.get("identity") is None), None)
        if fs:
            body = {"enabled": bool(prev.get("enabled"))}
            if prev.get("feature_state_value") is not None:
                body["feature_state_value"] = prev["feature_state_value"]
            r = await api.c.patch(f"/environments/{c['api_key']}/featurestates/{fs['id']}/", json=body)
            from ..config import settings as _cfg

            await slack.post(slack.card(
                ":rewind:", f"Reverted {c['feature']} in {c['env']}",
                fields=[("restored to", f"`{prev.get('feature_state_value')}` {'on' if prev.get('enabled') else 'off'}"),
                        ("Flagsmith", str(r.status_code)), ("via", "flag-steroid")],
                actions=[("Open flag", f"{_cfg().steroid_public_url.rstrip('/')}/flags/{c['feature']}?env={c['environment_id']}")]))
    finally:
        await api.aclose()
    return RedirectResponse("/changes", status_code=303)


@router.post("/flags/{feature}/set")
async def flag_set(feature: str, env: int = Form(...), enabled: str = Form("off"), value: str = Form(""), confirm: str = Form("")):
    """Set a flag's ENVIRONMENT DEFAULT from flag-steroid. Same scope and same PATCH as Revert: never a segment
    or identity override, which stay read-only and deep-link to Flagsmith. The change comes back through the
    organisation webhook, so it lands in /changes with a risk score like any other change."""
    from fastapi.responses import RedirectResponse

    from ..config import settings as cfg
    from ..notify import slack
    from ..sync.flagsmith_api import Flagsmith

    back = f"/flags/{feature}?env={env}"
    s = cfg()
    if not (s.flagsmith_master_api_key or s.credentials().get("token")):
        return RedirectResponse(f"{back}&err=noauth", status_code=303)
    e = await db.fetch_one("select id, api_key, name from fs_environment where id = :e", e=env)
    f = await db.fetch_one("select f.id from fs_feature f join fs_environment e on e.project_id = f.project_id where e.id = :e and f.name = :n", e=env, n=feature)
    if not e or not f:
        return RedirectResponse(f"{back}&err=unknown", status_code=303)

    want_on = enabled == "on"
    api = Flagsmith()
    try:
        states = await api.list(f"/environments/{e['api_key']}/featurestates/", feature=f["id"])
        fs = next((x for x in states if x.get("feature_segment") is None and x.get("identity") is None), None)
        if not fs:
            return RedirectResponse(f"{back}&err=nostate", status_code=303)
        before = {"enabled": fs.get("enabled"), "value": fs.get("feature_state_value")}
        body: dict = {"enabled": want_on}
        if value != "" and str(before["value"]) != value:
            body["feature_state_value"] = value
        r = await api.c.patch(f"/environments/{e['api_key']}/featurestates/{fs['id']}/", json=body)
        ok = r.status_code < 300
        if ok:
            await slack.post(slack.card(
                ":joystick:", f"{feature} changed in {e['name']}",
                fields=[("before", f"`{before['value']}` {'on' if before['enabled'] else 'off'}"),
                        ("after", f"`{body.get('feature_state_value', before['value'])}` {'on' if want_on else 'off'}"),
                        ("scope", "environment default"), ("via", "flag-steroid")],
                actions=[("Open flag", f"{s.steroid_public_url.rstrip('/')}/flags/{feature}?env={env}")]))
    finally:
        await api.aclose()
    return RedirectResponse(f"{back}&{'saved=1' if ok else 'err=' + str(r.status_code)}", status_code=303)


@router.get("/whatif", response_class=HTMLResponse)
async def whatif_page(request: Request, env: int = 0, seg: int | None = None) -> HTMLResponse:
    from ..insights import rules as R

    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    q = request.query_params
    conds = []
    for i in range(3):
        if q.get(f"p{i}") and q.get(f"v{i}", "") != "" or q.get(f"o{i}") in ("IS_SET", "IS_NOT_SET") and q.get(f"p{i}"):
            conds.append({"property": q.get(f"p{i}"), "operator": q.get(f"o{i}") or "EQUAL", "value": q.get(f"v{i}", "")})
        else:
            conds.append(None)
    active = [c for c in conds if c]
    r = await aggregates.whatif(env, active, seg) if active else None
    segments = await db.fetch_all("select s.id, s.name from fs_segment s join fs_environment e on e.project_id = s.project_id where e.id = :e and s.name not like 'experiment-%' order by s.name", e=env)
    keys = await aggregates.trait_keys(env)
    samples = {k["key"]: list(k["sample"] or []) for k in keys}
    return await render(request, "whatif.html", envs=envs, env=env, keys=keys, samples=samples, ops=R.OPERATORS, conds=conds, seg=seg, segments=segments, r=r, page="whatif")


@router.get("/debt", response_class=HTMLResponse)
async def debt_page(request: Request, env: int = 0, days: int = 30) -> HTMLResponse:
    envs = await _envs()
    env = env or (envs[0]["id"] if envs else 0)
    return await render(request, "debt.html", envs=envs, env=env, days=days, rows=await aggregates.debt(env, days), page="debt")


@router.post("/debt/{feature_id}/archive")
async def archive(feature_id: int):
    from fastapi.responses import RedirectResponse

    from ..notify import slack
    from ..sync.flagsmith_api import Flagsmith

    f = await db.fetch_one("select id, name, project_id from fs_feature where id = :i", i=feature_id)
    if f:
        api = Flagsmith()
        try:
            r = await api.c.patch(f"/projects/{f['project_id']}/features/{f['id']}/", json={"is_archived": True})
            from ..config import settings as _cfg

            await slack.post(slack.card(
                ":wastebasket:", f"Archived {f['name']}",
                fields=[("Flagsmith", str(r.status_code)), ("via", "flag-steroid debt board")],
                body="It served one value for the whole evidence window, with no config change and no experiment.",
                actions=[("Debt board", f"{_cfg().steroid_public_url.rstrip('/')}/debt")]))
        finally:
            await api.aclose()
    return RedirectResponse("/debt", status_code=303)


@router.get("/drift", response_class=HTMLResponse)
async def drift_page(request: Request, project: int = 0) -> HTMLResponse:
    envs = await _envs()
    project = project or ((await db.fetch_one("select min(project_id) as p from fs_environment")) or {}).get("p") or 0
    return await render(request, "drift.html", envs=envs, d=await aggregates.drift(project), page="drift")
