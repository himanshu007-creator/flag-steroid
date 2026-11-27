"""Read-only AI surface (D31): Explain this check, Explain this why-card, and the ⌘K natural-language ask routed to read-only
registry functions. Every response renders the deterministic twin first; the model only adds a grounded narration on top."""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import db
from ..checks import runner
from ..insights import why
from .provider import AIConfig, complete

router = APIRouter(prefix="/ai")

async def tool_catalog() -> dict[str, str]:
    """One registry for both audiences: the in-app assistant and any MCP client see the same tools."""
    from ..mcp_server import server

    return {t.name: (t.description or "").split("\n")[0] for t in await server.list_tools()}


async def run_tool(name: str, args: dict, env: int) -> dict:
    """Call an MCP tool and return its structured result, so the UI and external agents cannot drift apart."""
    import json as _json

    from ..mcp_server import server

    args = dict(args or {})
    names = {t.name for t in await server.list_tools()}
    if name not in names:
        return {"error": f"unknown tool {name}", "available": sorted(names)}
    schema = next((t.input_schema or {} for t in await server.list_tools() if t.name == name), {})
    if "env" in (schema.get("properties") or {}) and not args.get("env"):
        args["env"] = env
    res = await server.call_tool(name, args)
    if getattr(res, "structured_content", None):
        return res.structured_content
    for block in getattr(res, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                return _json.loads(text)
            except ValueError:
                return {"result": text}
    return {"result": "no content"}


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
    from ..views.pages import NAV

    # the nav is the source of truth, so a new page is searchable the moment it is added
    items = [(label, "page", href + (f"?env={env}" if key not in ("doctor", "settings", "drift", "experiments") else ""))
             for _group, key, label, href, _ic, _tip in NAV]
    items += [(f"experiment {r['name']}", "experiment", f"/experiments/{r['id']}") for r in await db.fetch_all("select id, name from fs_experiment")]
    items += [(f"flag {r['name']}", "flag", f"/flags/{r['name']}?env={env}") for r in await db.fetch_all("select name from fs_feature")]
    items += [(f"segment {r['name']}", "segment", f"/segments?env={env}") for r in await db.fetch_all("select name from fs_segment")]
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
    catalog = await tool_catalog()
    page = (body.get("page") or "").strip()
    where = f"\nThe user is on the {page} page of flag-steroid." if page else ""
    chooser = ("Pick ONE tool for the question and extract its arguments. Reply with JSON only: "
               '{"tool": name, "args": {...}}. Tools: ' + json.dumps(catalog))
    try:
        choice, _ = await complete(cfg, f"Question: {q}{where}", system=chooser, max_tokens=160)
        m = re.search(r"\{.*\}", choice, re.S)
        pick = json.loads(m.group(0)) if m else {"tool": "list_experiments", "args": {}}
        tool, args = pick.get("tool", "list_experiments"), pick.get("args") or {}
        if tool not in catalog:
            tool, args = "list_flags", {}
        data = await run_tool(tool, args, env)
        system = ("You are flag-steroid, a sidecar that records every Flagsmith evaluation with its reason. "
                  "Answer only from the tool result. Be specific: name flags, identities, segments and numbers. "
                  "Two or three sentences. If the data does not answer the question, say so and name the tool that would.")
        answer, usage = await complete(cfg, f"Question: {q}{where}\nTool used: {tool}\n\nDATA:\n{json.dumps(data, default=str)[:12000]}", system=system)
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
