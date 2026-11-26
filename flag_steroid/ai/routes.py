"""Read-only AI surface (D31): Explain this check, Explain this why-card, and the ⌘K natural-language ask routed to read-only
registry functions. Every response renders the deterministic twin first; the model only adds a grounded narration on top."""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import db, doctor
from ..checks import runner
from ..insights import value_change, why
from .provider import AIConfig, complete

router = APIRouter(prefix="/ai")

READ_TOOLS = {
    "list_experiments": "list experiments with status and last check result",
    "check_experiment": "run the 8 checks on one experiment; args: {experiment: id or name}",
    "identity": "what an identity currently gets and its value-change timeline; args: {identifier}",
    "why": "why one identity gets one flag's value; args: {identifier, feature}",
    "doctor": "self-hosting health: webhooks, task processor, events",
}


async def run_tool(name: str, args: dict, env: int) -> dict:
    if name == "list_experiments":
        return {"experiments": await db.fetch_all("select x.id, x.name, x.status, f.name as feature, (select status from check_run c where c.experiment_id = x.id order by ran_at desc limit 1) as last_check "
                                                  "from fs_experiment x join fs_feature f on f.id = x.feature_id order by x.id")}
    if name == "check_experiment":
        r = await runner.run(args.get("experiment") or 1, persist=False)
        return {k: v for k, v in r.items() if k != "ran_at"}
    if name == "identity":
        ident = args.get("identifier", "")
        st = await db.fetch_one("select received_at, traits, segments, flags from identity_event where environment_id = :e and identity = :i order by received_at desc limit 1", e=env, i=ident)
        if st:
            st["reasons"] = [{"feature": f["feature"], "value": f.get("value"), **why.ladder(f, st["segments"])} for f in st["flags"]]
        return {"identity": ident, "state": st, "changes": await value_change.timeline(env, ident)}
    if name == "why":
        return await why.card(env, args.get("identifier", ""), args.get("feature", "")) or {"error": "no evaluation seen for that identity/flag"}
    if name == "doctor":
        return {"rows": [r.__dict__ if hasattr(r, "__dict__") else {"name": r.name, "status": r.status, "detail": r.detail, "fix": r.fix} for r in await doctor.run()]}
    return {"error": f"unknown tool {name}"}


def _twin_html(twin: str, ai: str | None, usage: dict | None, err: str | None, has_key: bool) -> str:
    out = f'<div class="twin"><pre>{twin}</pre>'
    if ai:
        out += f'<div class="ai"><b>AI</b> {ai}<div class="muted small">{usage.get("model")} · {usage.get("input")} in / {usage.get("output")} out tokens · read-only, grounded on the data above</div></div>'
    elif err:
        out += f'<div class="muted small">AI unavailable: {err}</div>'
    elif not has_key:
        out += '<div class="muted small">Add an AI key in <a href="/settings">settings</a> for a grounded narration of exactly this data.</div>'
    return out + "</div>"


async def _narrate(request: Request, prompt: str, data: dict) -> tuple[str | None, dict | None, str | None, bool]:
    cfg = AIConfig.from_headers(request.headers)
    if not cfg:
        return None, None, None, False
    try:
        text, usage = await complete(cfg, prompt + "\n\nDATA:\n" + json.dumps(data, default=str)[:12000])
        return text, usage, None, True
    except httpx.HTTPStatusError as e:
        return None, None, f"{e.response.status_code} from {cfg.provider}", True
    except httpx.HTTPError as e:
        return None, None, type(e).__name__, True


@router.get("/explain/check", response_class=HTMLResponse)
async def explain_check(request: Request, exp: int, check: str) -> HTMLResponse:
    report = await runner.run(exp, persist=False)
    c = next((x for x in report["checks"] if x["name"] == check), None)
    if not c:
        return HTMLResponse("unknown check", status_code=404)
    twin = f"{c['status']} · {c['why']}" + (f"\nfix: {c['fix_hint']}" if c.get("fix_hint") else "") + f"\nevidence: {json.dumps(c['evidence'], default=str)}"
    ai, usage, err, has = await _narrate(request, f"Explain check '{check}' for experiment '{report['experiment']['name']}' in three lines: why it fired, who is affected, what to do first.",
                                         {"check": c, "experiment": report["experiment"], "numbers": report["steroid_numbers"]})
    return HTMLResponse(_twin_html(twin, ai, usage, err, has))


@router.get("/explain/why", response_class=HTMLResponse)
async def explain_why(request: Request, env: int, identifier: str, feature: str) -> HTMLResponse:
    card = await why.card(env, identifier, feature)
    if not card:
        return HTMLResponse("no evaluation seen", status_code=404)
    twin = why.card_text(card)
    ai, usage, err, has = await _narrate(request, f"In three lines, tell a product manager why {identifier} currently gets {feature}={card['value']}, what changed it last and whether that was a trait or a config change.", card)
    return HTMLResponse(_twin_html(twin, ai, usage, err, has))


def fuzzy(q: str, items: list[tuple[str, str, str]]) -> list[dict]:
    """Deterministic twin of the NL ask: fuzzy match over (label, kind, href)."""
    ql = q.lower()
    scored = [(max(SequenceMatcher(None, ql, lab.lower()).ratio(), 1.0 if ql in lab.lower() else 0), lab, kind, href) for lab, kind, href in items]
    return [{"label": lab, "kind": kind, "href": href, "score": round(s, 2)} for s, lab, kind, href in sorted(scored, reverse=True) if s > 0.35][:8]


async def palette_items(env: int) -> list[tuple[str, str, str]]:
    items = [("Debugger", "page", f"/?env={env}"), ("Experiments", "page", "/experiments"), ("Doctor", "page", "/doctor"), ("Guardrail", "page", "/guard"), ("Settings", "page", "/settings")]
    items += [(f"experiment {r['name']}", "experiment", f"/experiments/{r['id']}") for r in await db.fetch_all("select id, name from fs_experiment")]
    items += [(f"flag {r['name']}", "flag", f"/?env={env}&q=") for r in await db.fetch_all("select name from fs_feature")]
    items += [(f"identity {r['identity']}", "identity", f"/identity/{r['identity']}?env={env}") for r in await db.fetch_all(
        "select distinct identity from identity_event where environment_id = :e order by identity limit 300", e=env)]
    return items


@router.post("/ask")
async def ask(request: Request) -> JSONResponse:
    body = await request.json()
    q, env = (body.get("q") or "").strip(), int(body.get("env") or 1)
    matches = fuzzy(q, await palette_items(env))
    cfg = AIConfig.from_headers(request.headers)
    if not cfg or not q:
        return JSONResponse({"mode": "search", "matches": matches})
    chooser = ("Pick ONE read-only tool for the question and extract its arguments. Reply with JSON only: {\"tool\": name, \"args\": {...}}. Tools: " + json.dumps(READ_TOOLS))
    try:
        choice, _ = await complete(cfg, f"Question: {q}", system=chooser, max_tokens=120)
        m = re.search(r"\{.*\}", choice, re.S)
        pick = json.loads(m.group(0)) if m else {"tool": "list_experiments", "args": {}}
        tool, args = pick.get("tool", "list_experiments"), pick.get("args") or {}
        if tool not in READ_TOOLS:
            tool, args = "list_experiments", {}
        data = await run_tool(tool, args, env)
        answer, usage = await complete(cfg, f"Question: {q}\nAnswer from this tool result only ({tool}).\n\nDATA:\n{json.dumps(data, default=str)[:12000]}")
        return JSONResponse({"mode": "ai", "tool": tool, "args": args, "answer": answer, "usage": usage, "matches": matches[:3]})
    except httpx.HTTPError as e:
        return JSONResponse({"mode": "search", "matches": matches, "error": f"AI call failed: {type(e).__name__}"})


@router.post("/validate-key")
async def validate_key(request: Request) -> JSONResponse:
    cfg = AIConfig.from_headers(request.headers)
    if not cfg:
        return JSONResponse({"ok": False, "error": "no key"}, status_code=400)
    try:
        text, usage = await complete(cfg, "Reply with the single word: ready", system="You are a connectivity probe.", max_tokens=5)
        return JSONResponse({"ok": True, "model": usage.get("model"), "reply": text[:40]})
    except httpx.HTTPStatusError as e:
        return JSONResponse({"ok": False, "error": f"{e.response.status_code}: {e.response.text[:160]}"}, status_code=400)
    except httpx.HTTPError as e:
        return JSONResponse({"ok": False, "error": type(e).__name__}, status_code=400)
