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
