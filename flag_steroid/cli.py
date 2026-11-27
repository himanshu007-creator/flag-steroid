"""`steroid` CLI."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

app = typer.Typer(no_args_is_help=True, add_completion=False, help="flag-steroid: flags on steroids for self-hosted Flagsmith.")
con = Console()
COLOR = {"PASS": "green", "WARN": "yellow", "FAIL": "red", "SKIP": "dim"}


@app.command()
def serve(host: str = "0.0.0.0", port: int = 8088) -> None:
    """Run the web app + ingest + sync."""
    uvicorn.run("flag_steroid.app:app", host=host, port=port, proxy_headers=True)


@app.command()
def bootstrap(demo: bool = typer.Option(False, help="create a demo user/org/project/env on a fresh Flagsmith"),
              env: str | None = typer.Option(None, help="only this environment (api key or name)"),
              print_sql: bool = typer.Option(False, help="print the webhook SQL instead of executing it"),
              skip_verify: bool = typer.Option(False)) -> None:
    """Wire Flagsmith webhooks + warehouse to flag-steroid and verify the echo."""
    from . import bootstrap as b
    raise typer.Exit(0 if asyncio.run(b.run(demo, env, print_sql, skip_verify)) else 1)


@app.command()
def doctor(as_json: bool = typer.Option(False, "--json")) -> None:
    """Is my self-hosted Flagsmith actually delivering webhooks, audit logs and events?"""
    from . import doctor as d
    rows = asyncio.run(d.run())
    if as_json:
        print(json.dumps([asdict(r) for r in rows]))
    else:
        t = Table(title="steroid doctor", show_lines=False)
        t.add_column("check"); t.add_column("status"); t.add_column("detail"); t.add_column("fix")
        for r in rows:
            t.add_row(r.name, f"[{COLOR[r.status]}]{r.status}[/]", r.detail, r.fix)
        con.print(t)
    raise typer.Exit(1 if any(r.status == "FAIL" for r in rows) else 0)


@app.command()
def check(experiment: str = typer.Argument(..., help="experiment id or name"), as_json: bool = typer.Option(False, "--json"),
          strict: bool = typer.Option(False, help="exit 2 on WARN")) -> None:
    """Run the 8 checks on one experiment. Exit 0 PASS, 1 FAIL, 2 WARN with --strict. `--json` is the CI story."""
    from .checks import runner

    report = asyncio.run(runner.run(experiment))
    if as_json:
        print(json.dumps(report, default=str))
    else:
        x = report["experiment"]
        t = Table(title=f"steroid check · {x['name']} (#{x['id']}, {x['status']}) · feature {x['feature']}")
        t.add_column("#"); t.add_column("check"); t.add_column("status"); t.add_column("why"); t.add_column("fix")
        for i, r in enumerate(report["checks"], 1):
            t.add_row(str(i), r["name"], f"[{COLOR[r['status']]}]{r['status']}[/]", r["why"], r["fix_hint"])
        con.print(t)
        if report["steroid_numbers"]:
            con.print("reconciliation (identities / conversions):", {k: f"{v['n']} / {v['sum']}" for k, v in report["steroid_numbers"]["variants"].items()},
                      f"excluded {report['steroid_numbers']['excluded_identities']}", "· Flagsmith:", report["flagsmith_numbers"] or "not synced yet")
    code = 1 if report["status"] == "FAIL" else 2 if strict and report["status"] == "WARN" else 0
    raise typer.Exit(code)


@app.command()
def identity(identifier: str, env: int = typer.Option(0, help="environment id (default: first synced)"),
             at: str | None = typer.Option(None, help="ISO time: state as of then"), as_json: bool = typer.Option(False, "--json")) -> None:
    """What did this identity get, and why; plus every value flip with its likely cause."""
    from datetime import datetime

    from . import db
    from .insights import value_change, why

    async def go():
        await db.apply_schema()
        e = env or ((await db.fetch_one("select min(id) as id from fs_environment")) or {}).get("id") or 0
        evs = await db.fetch_all("select received_at, traits, segments, flags from identity_event where environment_id = :e and identity = :i order by received_at", e=e, i=identifier)
        at_dt = datetime.fromisoformat(at) if at else None
        state = next((x for x in reversed(evs) if not at_dt or x["received_at"] <= at_dt), None)
        return e, state, await value_change.timeline(e, identifier)

    e, state, changes = asyncio.run(go())
    if as_json:
        print(json.dumps({"identity": identifier, "environment": e, "state": state, "changes": changes}, default=str)); return
    if not state:
        con.print(f"[yellow]no evaluations seen for {identifier} in environment {e}[/]"); raise typer.Exit(1)
    con.print(f"[bold]{identifier}[/] · env {e} · as of {state['received_at']:%Y-%m-%d %H:%M:%S}Z · traits {state['traits']}")
    t = Table(show_header=True); t.add_column("flag"); t.add_column("value"); t.add_column("reason")
    for f in state["flags"]:
        lad = why.ladder(f, state["segments"])
        t.add_row(f["feature"], str(f.get("value")), lad["label"] + ("" if lad["from_flagsmith"] else " (derived)"))
    con.print(t)
    if changes:
        t = Table(title="value changes"); t.add_column("at"); t.add_column("flag"); t.add_column("change"); t.add_column("likely cause"); t.add_column("evidence")
        for c in changes:
            t.add_row(f"{c['changed_at']:%m-%d %H:%M:%S}Z", c["feature"], f"{c['old_value']} → {c['new_value']}", c["cause"], c["evidence"] or "")
        con.print(t)


@app.command()
def why(identifier: str = typer.Option(...), feature: str = typer.Option(...), env: int = typer.Option(0), as_json: bool = typer.Option(False, "--json")) -> None:
    """The shareable why-card as text (paste into Slack) or JSON."""
    from . import db
    from .insights import why as w

    async def go():
        await db.apply_schema()
        e = env or ((await db.fetch_one("select min(id) as id from fs_environment")) or {}).get("id") or 0
        return await w.card(e, identifier, feature)

    c = asyncio.run(go())
    if not c:
        con.print("[yellow]no evaluation of that flag seen for that identity[/]"); raise typer.Exit(1)
    print(json.dumps(c, default=str) if as_json else w.card_text(c))


@app.command(name="demo-fix")
def demo_fix() -> None:
    """Repair the demo trap (set the missing variant key). Then restart demo-app with DEMO_MODE=fixed."""
    from . import bootstrap as b
    raise typer.Exit(0 if asyncio.run(b.demo_fix()) else 1)


@app.command()
def prune(keep_days: int = typer.Option(30), yes: bool = typer.Option(False, "--yes", help="actually delete (default is dry-run)")) -> None:
    """Delete duplicate exposures and events older than --keep-days from Flagsmith's events table. Never touches a running experiment's window."""
    from . import db
    from .prune import pruner

    async def go():
        await db.apply_schema()
        p = await pruner.plan(keep_days)
        if yes and p["ids"]:
            p["deleted"] = await pruner.execute(p["ids"])
        return p

    p = asyncio.run(go())
    ids = p.pop("ids")
    con.print(p)
    con.print(f"[green]deleted {p['deleted']} rows[/]" if "deleted" in p else f"[yellow]dry-run: {len(ids)} rows would be deleted; add --yes[/]")


@app.command()
def mcp() -> None:
    """Serve flag-steroid's insights over MCP on stdio, for Claude Desktop, Claude Code or Cursor.

    The deployed container also serves the same tools at {STEROID_PUBLIC_URL}/mcp over streamable HTTP.
    """
    from .mcp_server import stdio

    stdio()


notify_app = typer.Typer(help="Slack incoming-webhook target for check transitions, flag diffs and impact lines.")
app.add_typer(notify_app, name="notify")


@notify_app.command("add")
def notify_add(url: str) -> None:
    from . import db
    from .notify import slack

    async def go():
        await db.apply_schema(); await slack.set_target(url)
    asyncio.run(go()); con.print("[green]✓[/] Slack target saved")


@notify_app.command("test")
def notify_test() -> None:
    from . import db
    from .notify import slack

    async def go():
        await db.apply_schema()
        return await slack.post({"text": ":syringe: flag-steroid is connected. Check transitions, flag diffs and impact counts will land here."})
    con.print("[green]✓ sent[/]" if asyncio.run(go()) else "[red]✗ not sent (no target or Slack rejected it)[/]")


@notify_app.command("remove")
def notify_remove() -> None:
    from . import db
    from .notify import slack

    async def go():
        await db.apply_schema(); await slack.set_target(None)
    asyncio.run(go()); con.print("removed")


@app.command()
def explain(target: str = typer.Argument(..., help="check name (with --experiment) or an identity (with --feature)"),
            experiment: str | None = typer.Option(None), feature: str | None = typer.Option(None), env: int = typer.Option(0)) -> None:
    """Deterministic explanation always; AI narration on top when STEROID_AI_KEY (+ STEROID_AI_PROVIDER/MODEL) is set."""
    import httpx

    from . import db
    from .ai.provider import AIConfig, complete
    from .ai.routes import run_tool
    from .insights import why as w

    async def go():
        await db.apply_schema()
        e = env or ((await db.fetch_one("select min(id) as id from fs_environment")) or {}).get("id") or 1
        if experiment:
            data = await run_tool("check_experiment", {"experiment": experiment}, e)
            c = next((x for x in data["checks"] if x["name"] == target), None)
            if not c:
                return f"no check named {target}; have: {[x['name'] for x in data['checks']]}", None
            twin = f"{c['status']} · {c['why']}" + (f"\nfix: {c['fix_hint']}" if c.get("fix_hint") else "")
            prompt, payload = f"Explain check {target} for experiment {data['experiment']['name']} in three lines: why, who is affected, what to do first.", {"check": c, "experiment": data["experiment"], "numbers": data["steroid_numbers"]}
        else:
            if not feature:
                return "pass --feature with an identity, or --experiment with a check name", None
            card = await w.card(e, target, feature)
            if not card:
                return "no evaluation seen for that identity/flag", None
            twin, prompt, payload = w.card_text(card), f"In three lines: why does {target} get {feature}={card['value']}, what changed it last, trait or config?", card
        cfg = AIConfig.from_headers({})
        if not cfg:
            return twin, "(set STEROID_AI_KEY for an AI narration; this is the deterministic twin)"
        try:
            text, usage = await complete(cfg, prompt + "\n\nDATA:\n" + json.dumps(payload, default=str)[:12000])
            return twin, f"AI ({usage.get('model')}, {usage.get('input')} in / {usage.get('output')} out): {text}"
        except httpx.HTTPError as ex:
            return twin, f"(AI unavailable: {type(ex).__name__})"

    twin, ai = asyncio.run(go())
    con.print(twin)
    if ai:
        con.print(f"[yellow]{ai}[/]")


@app.command()
def stale(env: int = typer.Option(0), days: int = typer.Option(30), as_json: bool = typer.Option(False, "--json")) -> None:
    """Which flags can I delete? Evidence-based: what each flag actually served, not when it was edited."""
    from . import db
    from .insights import aggregates

    async def go():
        await db.apply_schema()
        e = env or ((await db.fetch_one("select min(id) as id from fs_environment")) or {}).get("id") or 1
        return await aggregates.debt(e, days)

    rows = asyncio.run(go())
    if as_json:
        print(json.dumps(rows, default=str)); return
    t = Table(title=f"steroid stale · {days} d"); t.add_column("verdict"); t.add_column("flag"); t.add_column("why"); t.add_column("fix")
    col = {"REMOVE": "red", "INACTIVE": "dim", "PERMANENT?": "yellow", "ACTIVE": "green"}
    for r in rows:
        t.add_row(f"[{col[r['verdict']]}]{r['verdict']}[/]", r["name"], r["why"], r["fix"])
    con.print(t)


@app.command()
def replay(identifier: str, env: int = typer.Option(0), at: str | None = typer.Option(None), write: str | None = typer.Option(None, help="write a Flagsmith offline/bootstrap flags JSON here")) -> None:
    """Reproduce a user's exact flag state locally: prints flags + reasons, optionally writes flags.local.json for the SDK's offline handler."""
    from datetime import datetime

    from . import db

    async def go():
        await db.apply_schema()
        e = env or ((await db.fetch_one("select min(id) as id from fs_environment")) or {}).get("id") or 0
        evs = await db.fetch_all("select received_at, traits, flags from identity_event where environment_id = :e and identity = :i order by received_at", e=e, i=identifier)
        at_dt = datetime.fromisoformat(at) if at else None
        return next((x for x in reversed(evs) if not at_dt or x["received_at"] <= at_dt), None)

    st = asyncio.run(go())
    if not st:
        con.print("[yellow]no evaluation seen[/]"); raise typer.Exit(1)
    t = Table(title=f"{identifier} as of {st['received_at']:%Y-%m-%d %H:%M:%S}Z · traits {st['traits']}"); t.add_column("flag"); t.add_column("enabled"); t.add_column("value"); t.add_column("reason")
    for f in st["flags"]:
        t.add_row(f["feature"], str(f.get("enabled")), str(f.get("value")), f.get("reason") or "derived")
    con.print(t)
    if write:
        doc = {"identity": identifier, "traits": st["traits"], "flags": [{"feature": {"name": f["feature"], "id": f.get("feature_id")}, "enabled": f.get("enabled"), "feature_state_value": f.get("value")} for f in st["flags"]]}
        open(write, "w").write(json.dumps(doc, indent=1))
        con.print(f"[green]✓[/] wrote {write} (feed it to your SDK's offline handler / default flag handler to run the app as {identifier})")


@app.command()
def combos(env: int = typer.Option(0), top: int = typer.Option(10), hours: int = typer.Option(24)) -> None:
    """Real flag-state combinations by identity count: test the few tuples that cover most users instead of 2^n."""
    from . import db

    async def go():
        await db.apply_schema()
        e = env or ((await db.fetch_one("select min(id) as id from fs_environment")) or {}).get("id") or 1
        return await db.fetch_all("""with last as (select distinct on (identity) identity, flags from identity_event where environment_id = :e and received_at > now() - make_interval(hours => :h) order by identity, received_at desc),
            combo as (select identity, string_agg(f->>'feature' || '=' || coalesce(f->>'value','null'), ', ' order by f->>'feature') as c from last, jsonb_array_elements(flags) f group by identity)
            select c, count(*) as n from combo group by c order by n desc limit :t""", e=e, h=hours, t=top)

    rows = asyncio.run(go())
    total = sum(r["n"] for r in rows) or 1
    t = Table(title=f"flag-state combinations · {hours} h"); t.add_column("identities"); t.add_column("share"); t.add_column("combination")
    for r in rows:
        t.add_row(str(r["n"]), f"{100 * r['n'] / total:.0f} %", r["c"])
    con.print(t)


@app.command()
def sync() -> None:
    """One config sync from the Flagsmith Management API."""
    from . import db
    from .sync.poller import sync_once

    async def go():
        await db.apply_schema()
        return await sync_once()
    con.print(asyncio.run(go()))


if __name__ == "__main__":
    app()
