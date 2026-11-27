"""Guardrail kill-switch (D23): POST /guard/{token} from Alertmanager, Grafana, Sentry or anything that can name a flag.
Only ARMED flags are acted on; dry-run is the default and logs what it would have done. Re-enable is always manual."""
from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import db
from ..config import settings
from ..notify import slack
from ..sync.flagsmith_api import Flagsmith

router = APIRouter()
log = logging.getLogger("steroid.guard")


async def token() -> str:
    s = settings()
    if s.steroid_guard_token:
        return s.steroid_guard_token
    creds = s.credentials()
    if not creds.get("guard_token"):
        creds = s.save_credentials(guard_token=secrets.token_urlsafe(18))
    return creds["guard_token"]


def parse(payload: dict) -> list[dict]:
    """→ [{feature, environment?, alert, source}]. Alertmanager/Grafana: alerts[].labels.flagsmith_feature; Sentry: tags; generic: {feature}."""
    out = []
    if isinstance(payload.get("alerts"), list):  # Alertmanager and Grafana unified alerting share this shape
        src = "grafana" if "orgId" in payload or payload.get("receiver") == "grafana" or "ruleUrl" in json.dumps(payload)[:4000] else "alertmanager"
        for a in payload["alerts"]:
            if a.get("status", "firing") != "firing":
                continue
            lab = a.get("labels") or {}
            if lab.get("flagsmith_feature"):
                out.append({"feature": lab["flagsmith_feature"], "environment": lab.get("flagsmith_environment"), "source": src,
                            "alert": f"{lab.get('alertname', 'alert')}: {(a.get('annotations') or {}).get('summary') or (a.get('annotations') or {}).get('description') or ''}".strip(": ")})
        return out
    ev = payload.get("event") or (payload.get("data") or {}).get("event")
    if isinstance(ev, dict):  # Sentry webhook / alert rule action
        tags = dict(t for t in (ev.get("tags") or []) if isinstance(t, list) and len(t) == 2)
        if tags.get("flagsmith_feature"):
            out.append({"feature": tags["flagsmith_feature"], "environment": tags.get("flagsmith_environment"), "source": "sentry",
                        "alert": f"sentry: {ev.get('title') or ev.get('message') or payload.get('message') or ''}"})
        return out
    if payload.get("feature"):
        out.append({"feature": payload["feature"], "environment": payload.get("environment"), "source": "generic", "alert": payload.get("alert") or payload.get("message") or "generic webhook"})
    return out


async def act(hit: dict, force_dry: bool = False) -> dict:
    """Disable the flag in every armed environment (or the one named). Dry-run unless the arm row says otherwise; force_dry is the page's test button."""
    envs = await db.fetch_all("select a.feature, a.environment_id, a.dry_run, e.api_key, e.name from guard_arm a join fs_environment e on e.id = a.environment_id "
                              "where a.armed and a.feature = :f and (cast(:env as text) is null or e.api_key = :env or e.name = :env)", f=hit["feature"], env=hit.get("environment"))
    results = []
    for a in envs:
        dry = a["dry_run"] or force_dry
        before, result = None, "dry-run: would disable"
        api = Flagsmith()
        try:
            feat = next((f for f in await api.list(f"/projects/{(await db.fetch_one('select project_id from fs_environment where id = :e', e=a['environment_id']))['project_id']}/features/") if f["name"] == a["feature"]), None)
            if feat:
                states = await api.list(f"/environments/{a['api_key']}/featurestates/", feature=feat["id"])
                fs = next((s for s in states if s.get("feature_segment") is None and s.get("identity") is None), None)
                before = {"enabled": fs.get("enabled"), "feature_state_value": fs.get("feature_state_value")} if fs else None
                if fs and not dry:
                    r = await api.c.patch(f"/environments/{a['api_key']}/featurestates/{fs['id']}/", json={"enabled": False})
                    result = f"disabled ({r.status_code})" if r.status_code < 300 else f"disable failed ({r.status_code} {r.text[:100]})"
                elif not fs:
                    result = "no environment default feature state found"
            else:
                result = "feature not found in project"
        finally:
            await api.aclose()
        await db.execute("insert into guard_action (at, source, feature, environment_id, alert, dry_run, result, before_state) values (now(), :s, :f, :e, :a, :d, :r, cast(:b as jsonb))",
                         s=hit["source"], f=a["feature"], e=a["environment_id"], a=hit["alert"], d=dry, r=result, b=json.dumps(before))
        await slack.post(slack.card(
            ":rotating_light:" if not dry else ":large_yellow_circle:",
            f"Guardrail {'would disable' if dry else 'disabled'} {a['feature']}",
            fields=[("environment", a["name"]), ("result", result), ("source", hit["source"]),
                    ("was", f"`{before.get('feature_state_value')}` {'on' if before.get('enabled') else 'off'}" if before else "unknown")],
            body=hit["alert"],
            context="dry run — nothing changed in Flagsmith" if dry else "re-enable is manual, in Flagsmith",
            actions=[("Open flag in flag-steroid", f"{settings().steroid_public_url.rstrip('/')}/flags/{a['feature']}?env={a['environment_id']}"),
                     ("Guardrail log", f"{settings().steroid_public_url.rstrip('/')}/guard")]))
        results.append({"feature": a["feature"], "environment": a["name"], "dry_run": dry, "result": result, "before": before})
    if not envs:
        await db.execute("insert into guard_action (at, source, feature, environment_id, alert, dry_run, result) values (now(), :s, :f, null, :a, true, 'ignored: flag not armed')",
                         s=hit["source"], f=hit["feature"], a=hit["alert"])
        results.append({"feature": hit["feature"], "result": "ignored: flag not armed"})
    return {"hit": hit, "actions": results}


@router.post("/guard/arm")
async def arm(feature: str = Form(...), environment_id: int = Form(...), armed: str = Form("off"), dry_run: str = Form("off")) -> RedirectResponse:
    await db.execute("insert into guard_arm (feature, environment_id, armed, dry_run) values (:f, :e, :a, :d) on conflict (feature, environment_id) do update set armed = excluded.armed, dry_run = excluded.dry_run",
                     f=feature, e=environment_id, a=armed == "on", d=dry_run == "on")
    return RedirectResponse("/guard", status_code=303)


@router.post("/guard/test", response_class=HTMLResponse)
async def guard_test(request: Request, feature: str = Form(...)) -> HTMLResponse:
    """Step 2's 'send test alert': runs the real pipeline against a sample payload, always dry-run, and returns the step-3 timeline."""
    from ..views.pages import T

    for hit in parse({"alerts": [{"status": "firing", "labels": {"alertname": "SteroidTestAlert", "flagsmith_feature": feature},
                                  "annotations": {"summary": "test alert sent from the flag-steroid Guardrail page"}}]}):
        await act(hit, force_dry=True)
    actions = await db.fetch_all("select * from guard_action order by at desc limit 20")
    return HTMLResponse(T.get_template("_guard_actions.html").render(actions=actions))


@router.post("/guard/{tok}")
async def guard(tok: str, request: Request) -> JSONResponse:
    if not secrets.compare_digest(tok, await token()):
        return JSONResponse({"ok": False, "error": "bad token"}, status_code=401)
    try:
        payload = json.loads(await request.body() or b"{}")
    except ValueError:
        return JSONResponse({"ok": False, "error": "not json"}, status_code=400)
    hits = parse(payload if isinstance(payload, dict) else {})
    return JSONResponse({"ok": True, "received_at": datetime.now(UTC).isoformat(), "hits": [await act(h) for h in hits]})


@router.get("/guard", response_class=HTMLResponse)
async def guard_page(request: Request) -> HTMLResponse:
    from ..views.pages import _envs, render

    arms = await db.fetch_all("select a.*, e.name as env from guard_arm a join fs_environment e on e.id = a.environment_id order by a.feature")
    feats = await db.fetch_all("select f.name, e.id as env_id, e.name as env from fs_feature f join fs_environment e on e.project_id = f.project_id order by f.name, e.id")
    actions = await db.fetch_all("select * from guard_action order by at desc limit 20")
    return await render(request, "guard.html", envs=await _envs(), arms=arms, feats=feats, actions=actions, token=await token(), public=settings().steroid_public_url, page="guard")
