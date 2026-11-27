"""`steroid doctor`: the self-hosting checklist nobody has. Each row PASS/WARN/FAIL with what to do."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from . import db
from .config import settings
from .sync.flagsmith_api import Flagsmith

DOCS = "https://docs.flagsmith.com/deployment/hosting/locally-api"


@dataclass(slots=True)
class Row:
    name: str
    status: str  # PASS | WARN | FAIL
    detail: str
    fix: str = ""


_CACHE: tuple[float, list[Row]] | None = None
_TTL = 15.0


async def run(force: bool = False) -> list[Row]:
    """Cached for a few seconds: these checks make live calls to Flagsmith and are read by the overview,
    the setup poll, the MCP health tool and the doctor page itself. Pass force=True for an explicit re-run."""
    global _CACHE
    now = time.monotonic()
    if not force and _CACHE and now - _CACHE[0] < _TTL:
        return _CACHE[1]
    rows = await _run()
    _CACHE = (now, rows)
    return rows


async def _run() -> list[Row]:
    s = settings()
    rows: list[Row] = []
    # 1 our DB
    try:
        await db.apply_schema()
        rows.append(Row("steroid database", "PASS", s.steroid_database_url.split("@")[-1]))
    except Exception as e:
        rows.append(Row("steroid database", "FAIL", str(e)[:200], "check STEROID_DATABASE_URL"))
        return rows
    # 2 Flagsmith API + auth
    api = Flagsmith(timeout=10)
    envs: list[dict] = []
    try:
        orgs = await api.organisations()
        for o in orgs:
            for p in await api.projects(o["id"]):
                envs += await api.environments(p["id"])
        rows.append(Row("Flagsmith API + auth", "PASS", f"{s.flagsmith_api_url} · {len(orgs)} org(s), {len(envs)} env(s)"))
    except Exception as e:
        rows.append(Row("Flagsmith API + auth", "FAIL", str(e)[:200], "set FLAGSMITH_API_URL / FLAGSMITH_MASTER_API_KEY or run `steroid bootstrap --demo`"))
        await api.aclose()
        return rows
    # 3 task processor (webhooks, audit logs and analytics all go through it). /processor/monitoring/ needs an admin
    # (403 for a normal user token), so fall back to "audit webhooks are arriving", which only the task processor can produce.
    a = await db.fetch_one("select max(received_at) as t, count(*) as n from audit_event")
    try:
        r = await api.c.get(s.flagsmith_api_url.rstrip("/") + "/processor/monitoring/")
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
            rows.append(Row("task processor", "PASS", f"queue waiting: {r.json().get('waiting')}"))
        elif a and a["t"] and (datetime.now(UTC) - a["t"]).total_seconds() < 86400:
            rows.append(Row("task processor", "PASS", f"inferred: audit webhook delivered {a['t']:%H:%M:%S}Z (monitoring endpoint {r.status_code}, needs an admin key)"))
        else:
            rows.append(Row("task processor", "WARN", f"monitoring endpoint {r.status_code} and no audit webhook received yet",
                            "run `flagsmith run-task-processor` with TASK_RUN_METHOD=TASK_PROCESSOR (" + DOCS + "), then change any flag"))
    except Exception as e:
        rows.append(Row("task processor", "WARN", f"{type(e).__name__}", "check FLAGSMITH_API_URL"))
    # 4 webhooks configured
    u = s.steroid_public_url.rstrip("/")
    missing = []
    for e in envs:
        try:
            hooks = await api.get(f"/environments/{e['api_key']}/integrations/webhook/")
        except httpx.HTTPStatusError:
            hooks = []
        if not any(h.get("url", "").startswith(u) for h in hooks or []):
            missing.append(e["name"])
    rows.append(Row("identity webhooks", "PASS" if not missing else "FAIL", "all environments" if not missing else f"missing for: {', '.join(missing)}",
                    "" if not missing else "run `steroid bootstrap`"))
    org_ok = False
    for o in orgs:
        try:
            org_ok |= any(h.get("url", "").startswith(u) and h.get("enabled") for h in await api.list(f"/organisations/{o['id']}/webhooks/"))
        except httpx.HTTPStatusError:
            pass
    rows.append(Row("organisation (audit) webhook", "PASS" if org_ok else "FAIL", "present" if org_ok else "not found", "" if org_ok else "run `steroid bootstrap`"))
    # 5 traffic seen
    last = await db.fetch_one("select max(received_at) as t, count(*) as n from identity_event where received_at > now() - interval '24 hours'")
    n = last["n"] if last else 0
    rows.append(Row("identity webhook traffic (24h)", "PASS" if n else "WARN", f"{n} evaluations, last {last['t'] if last and last['t'] else 'never'}",
                    "" if n else "evaluate an identity through an SDK (POST /api/v1/identities/); /flags/ and local evaluation never fire the webhook"))
    rows.append(Row("audit events received", "PASS" if a and a["n"] else "WARN", f"{a['n'] if a else 0} total, last {a['t'] if a and a['t'] else 'never'}",
                    "" if a and a["n"] else "change a flag in the Flagsmith UI; needs the task processor"))
    bad = await db.fetch_one("select count(*) as n from raw_webhook where sig_ok is false")
    if bad and bad["n"]:
        rows.append(Row("webhook signatures", "FAIL", f"{bad['n']} POST(s) with a bad signature", "secret mismatch between Flagsmith webhook rows and STEROID_WEBHOOK_SECRET"))
    # 6 experimentation events
    for e in envs:
        try:
            wc = await api.list(f"/environments/{e['api_key']}/warehouse-connections/")
        except httpx.HTTPStatusError as ex:
            rows.append(Row("experimentation", "WARN", f"{ex.response.status_code} from warehouse-connections", "set EXPERIMENTATION_ENABLED=true on Flagsmith"))
            break
        if not wc:
            rows.append(Row(f"warehouse connection · {e['name']}", "WARN", "none", "run `steroid bootstrap` (creates the Flagsmith-database connection)"))
            continue
        w = wc[0]
        rows.append(Row(f"warehouse connection · {e['name']}", "PASS" if w.get("status") == "connected" else "WARN",
                        f"{w.get('warehouse_type')} · {w.get('status')} · events: {w.get('total_events_received', '?')} · last {w.get('last_event_received_at') or 'never'}"))
    fe = db.flagsmith_engine()
    if fe:
        try:
            ev = await db.fetch_one("select count(*) as n, max(collected_at) as t from experimentation_sdkexperimentationevent", fe)
            rows.append(Row("Flagsmith DB · events table", "PASS" if ev and ev["n"] else "WARN", f"{ev['n'] if ev else 0} rows, last {ev['t'] if ev and ev['t'] else 'never'}",
                            "" if ev and ev["n"] else "SDK needs enable_events=True; events only land when the env's warehouse is 'Flagsmith database'"))
            par = await db.fetch_one(
                "select count(distinct identifier) as n from experimentation_sdkexperimentationevent where event='$flag_exposure' and collected_at > now() - interval '24 hours'", fe)
            ours = await db.fetch_all("select distinct identity from identity_event where received_at > now() - interval '24 hours'")
            if par and par["n"]:
                exp_ids = {r["identifier"] for r in await db.fetch_all(
                    "select distinct identifier from experimentation_sdkexperimentationevent where event='$flag_exposure' and collected_at > now() - interval '24 hours'", fe)}
                mine = {r["identity"] for r in ours}
                inter = len(exp_ids & mine)
                rows.append(Row("identifier parity (exposures ∩ webhook)", "PASS" if inter == len(exp_ids) else "WARN", f"{inter}/{len(exp_ids)} exposed identifiers also seen on the identity webhook",
                                "" if inter == len(exp_ids) else "SDK uses local evaluation or /flags/ for some users → their evaluations are invisible to the webhook"))
        except Exception as e:
            rows.append(Row("Flagsmith DB", "WARN", f"{type(e).__name__}: {str(e)[:120]}", "check FLAGSMITH_DATABASE_URL"))
    else:
        rows.append(Row("Flagsmith DB", "WARN", "FLAGSMITH_DATABASE_URL not set", "needed for the SQL webhook path and the 8 experiment checks"))
    await api.aclose()
    return rows
