"""`steroid bootstrap`: wire Flagsmith → flag-steroid.

1. (--demo) create user/org/project/env/server key on a fresh Flagsmith, store the token.
2. Identity webhook per environment + organisation webhook pointing at STEROID_PUBLIC_URL. The API refuses private URLs
   (Flagsmith's SSRF guard, no opt-out as of 2.295), so: public URL via API first, else SQL into Flagsmith's DB, else --print-sql.
3. Warehouse connection "Flagsmith database" per environment so experiment events land in the Flagsmith DB.
4. Verify: fire one identity evaluation and wait for its echo in our DB.
"""
from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime

import httpx
from rich.console import Console

from . import db
from .config import settings
from .sync.flagsmith_api import Flagsmith

con = Console()
DEMO_EMAIL, DEMO_PW = "demo@flag-steroid.local", "FlagSteroidDemo!2026"
PRIVATE_URL_MSG = "internal or private network"


def _ok(msg: str) -> None:
    con.print(f"[green]✓[/] {msg}")


def _bad(msg: str) -> None:
    con.print(f"[red]✗[/] {msg}")


def _warn(msg: str) -> None:
    con.print(f"[yellow]![/] {msg}")


async def seed_demo(api: Flagsmith, creds: dict) -> None:
    """Flags, a segment override, a metric and a running experiment, deliberately in the BROKEN starting state
    (MV option without a key → check 1 FAIL; `steroid demo-fix` repairs it)."""
    p, e = creds["project_id"], creds["env_key"]
    feats = {f["name"]: f for f in await api.list(f"/projects/{p}/features/")}
    if "checkout_button" not in feats:
        r = await api.post(f"/projects/{p}/features/", {"name": "checkout_button", "type": "MULTIVARIATE", "default_enabled": True, "initial_value": "control",
                                                        "multivariate_options": [{"type": "unicode", "string_value": "variant_a", "default_percentage_allocation": 50}]})
        feats["checkout_button"] = r.json()
        _ok("feature checkout_button (multivariate, option intentionally unkeyed)")
    if "dark_mode" not in feats:
        feats["dark_mode"] = (await api.post(f"/projects/{p}/features/", {"name": "dark_mode", "default_enabled": False, "initial_value": "off"})).json()
        _ok("feature dark_mode")
    if "legacy_banner" not in feats:  # the flag nobody dares delete: one value, never changed → Debt board REMOVE
        feats["legacy_banner"] = (await api.post(f"/projects/{p}/features/", {"name": "legacy_banner", "default_enabled": True, "initial_value": "v2-2024"})).json()
        _ok("feature legacy_banner (debt demo)")
    segs = {s["name"]: s for s in await api.list(f"/projects/{p}/segments/")}
    if "pro_users" not in segs:
        segs["pro_users"] = (await api.post(f"/projects/{p}/segments/", {"name": "pro_users", "project": p, "rules": [
            {"type": "ALL", "rules": [{"type": "ANY", "conditions": [{"operator": "EQUAL", "property": "plan", "value": "pro"}]}]}]})).json()
        r = await api.post("/features/feature-segments/", {"feature": feats["dark_mode"]["id"], "segment": segs["pro_users"]["id"], "environment": creds["env_id"]}, raise_=False)
        if r.status_code in (200, 201):
            fs_id = r.json()["id"]
            r2 = await api.post("/features/featurestates/", {"feature": feats["dark_mode"]["id"], "environment": creds["env_id"], "feature_segment": fs_id,
                                                              "enabled": True, "feature_state_value": {"type": "unicode", "string_value": "on"}}, raise_=False)
            (_ok if r2.status_code in (200, 201) else _bad)(f"segment override dark_mode=on for pro_users: {r2.status_code} {r2.text[:120] if r2.status_code >= 300 else ''}")
        else:
            _bad(f"feature-segment for pro_users: {r.status_code} {r.text[:120]}")
    # a second environment with one drifted flag, so the Drift page has a story (Production: dark_mode on by default, no pro_users override)
    envs = await api.environments(p)
    if not any(x["name"] == "Production" for x in envs):
        prod = (await api.post("/environments/", {"name": "Production", "project": p})).json()
        try:
            states = await api.list(f"/environments/{prod['api_key']}/featurestates/")
            dm = next((x for x in states if x.get("feature") == feats["dark_mode"]["id"] and x.get("feature_segment") is None and x.get("identity") is None), None)
            if dm:
                await api.c.patch(f"/environments/{prod['api_key']}/featurestates/{dm['id']}/", json={"enabled": True, "feature_state_value": "on"})
            _ok("environment Production (dark_mode drifted on purpose)")
        except httpx.HTTPError as ex:
            _warn(f"Production env created but could not set drift: {ex}")
    mets = await api.list(f"/environments/{e}/experiment-metrics/")
    m = mets[0]["id"] if mets else (await api.post(f"/environments/{e}/experiment-metrics/", {"name": "Purchases", "aggregation": "count", "direction": "up",
                                                                                                 "definition": {"version": 1, "event": "purchase"}})).json()["id"]
    exps = await api.list(f"/environments/{e}/experiments/")
    if not exps:
        f = feats["checkout_button"]
        mvo = (await api.list(f"/projects/{p}/features/{f['id']}/mv-options/"))[0]
        x = (await api.post(f"/environments/{e}/experiments/", {"feature": f["id"], "name": "Checkout button test", "hypothesis": "variant_a lifts purchases",
                                                                 "metrics": [{"metric": str(m), "expected_direction": "increase"}],
                                                                 "experiment_rollout": {"enabled": True, "rollout_percentage": 100, "feature_state_value": {"type": "string", "value": "control"},
                                                                                        "multivariate_feature_state_values": [{"multivariate_feature_option": mvo["id"], "percentage_allocation": 50}]}})).json()
        await api.post(f"/environments/{e}/experiments/{x['id']}/start/")
        _ok(f"experiment '{x['name']}' running")


async def demo_fix() -> bool:
    """Repair the seeded trap: give every unkeyed multivariate option its key (PATCH 500s on 2.295.2, so SQL)."""
    eng = db.flagsmith_engine()
    if not eng:
        _bad("FLAGSMITH_DATABASE_URL needed"); return False
    from sqlalchemy import text
    async with eng.begin() as conn:
        res = await conn.execute(text("update multivariate_multivariatefeatureoption set key = coalesce(string_value, cast(integer_value as text), cast(boolean_value as text)) where key is null returning id, key"))
        rows = res.fetchall()
    _ok(f"keyed {len(rows)} option(s): {[(r[0], r[1]) for r in rows]}") if rows else _ok("all options already keyed")
    return True


async def demo_account(api_base: str) -> dict:
    """Idempotent: signs up or logs in, reuses the first org/project/env. Returns credentials dict."""
    s = settings()
    async with httpx.AsyncClient(base_url=api_base.rstrip("/") + "/api/v1", timeout=30) as c:
        r = await c.post("/auth/users/", json={"email": DEMO_EMAIL, "password": DEMO_PW, "first_name": "Demo", "last_name": "User"})
        token = r.json().get("key") if r.status_code in (200, 201) else None
        if not token:
            r = await c.post("/auth/login/", json={"email": DEMO_EMAIL, "password": DEMO_PW})
            r.raise_for_status()
            token = r.json()["key"]
        c.headers["Authorization"] = f"Token {token}"
        orgs = (await c.get("/organisations/")).json()
        orgs = orgs.get("results", orgs)
        org = orgs[0] if orgs else (await c.post("/organisations/", json={"name": "flag-steroid demo"})).json()
        projs = (await c.get(f"/organisations/{org['id']}/projects/")).json()
        proj = projs[0] if projs else (await c.post("/projects/", json={"name": "Demo project", "organisation": org["id"]})).json()
        envs = (await c.get("/environments/", params={"project": proj["id"]})).json()
        envs = envs.get("results", envs)
        env = envs[0] if envs else (await c.post("/environments/", json={"name": "Development", "project": proj["id"]})).json()
        creds = s.credentials()
        if not creds.get("server_key"):
            r = await c.post(f"/environments/{env['api_key']}/api-keys/", json={"name": "flag-steroid demo-app"})
            r.raise_for_status()
            creds["server_key"] = r.json()["key"]
    _ok(f"demo account ready (org {org['id']}, project {proj['id']}, env {env['name']} {env['api_key']})")
    return s.save_credentials(token=token, org_id=org["id"], project_id=proj["id"], env_key=env["api_key"], env_id=env["id"],
                              server_key=creds["server_key"])


def webhook_sql(env_ids: list[int], org_id: int, public_url: str, secret: str) -> str:
    u = public_url.rstrip("/")
    parts = [
        f"insert into webhook_webhookconfiguration (url, secret, environment_id, uuid) select '{u}/ingest/identity', '{secret}', {e}, gen_random_uuid() "
        f"where not exists (select 1 from webhook_webhookconfiguration where environment_id={e});" for e in env_ids
    ]
    parts.append(
        f"insert into organisations_organisationwebhook (url, name, enabled, organisation_id, secret, uuid, created_at, updated_at) "
        f"select '{u}/ingest/flagsmith', 'flag-steroid', true, {org_id}, '{secret}', gen_random_uuid(), now(), now() "
        f"where not exists (select 1 from organisations_organisationwebhook where organisation_id={org_id} and url='{u}/ingest/flagsmith');"
    )
    return "\n".join(parts)


async def wire_webhooks(api: Flagsmith, org_id: int, envs: list[dict], public_url: str, secret: str, print_sql: bool) -> bool:
    """Try the API with the public URL; fall back to SQL. Returns True when webhooks are in place."""
    u = public_url.rstrip("/")
    private = False
    for e in envs:
        existing = await api.get(f"/environments/{e['api_key']}/integrations/webhook/")
        if any(w.get("url", "").startswith(u) for w in (existing or [])):
            _ok(f"identity webhook already set for env {e['name']}")
            continue
        r = await api.post(f"/environments/{e['api_key']}/integrations/webhook/", {"url": f"{u}/ingest/identity", "secret": secret}, raise_=False)
        if r.status_code in (200, 201):
            _ok(f"identity webhook created via API for env {e['name']}")
        elif PRIVATE_URL_MSG in r.text:
            private = True
        else:
            _bad(f"identity webhook for env {e['name']}: {r.status_code} {r.text[:200]}")
    hooks = await api.list(f"/organisations/{org_id}/webhooks/")
    if any(h.get("url", "").startswith(u) for h in hooks):
        _ok("organisation webhook already set")
    else:
        r = await api.post(f"/organisations/{org_id}/webhooks/", {"url": f"{u}/ingest/flagsmith", "enabled": True, "secret": secret}, raise_=False)
        if r.status_code in (200, 201):
            _ok("organisation webhook created via API")
        elif PRIVATE_URL_MSG in r.text:
            private = True
        else:
            _bad(f"organisation webhook: {r.status_code} {r.text[:200]}")
    if not private:
        return True
    _warn(f"Flagsmith refuses private webhook URLs ({u}); using the SQL path (Flagsmith/flagsmith validate_no_internal_address has no allowlist yet)")
    sql = webhook_sql([e["id"] for e in envs], org_id, public_url, secret)
    if print_sql or not settings().flagsmith_database_url:
        con.print("[bold]Run this against the Flagsmith database:[/]")
        con.print(sql)
        return False
    async with db.flagsmith_engine().begin() as conn:  # type: ignore[union-attr]
        from sqlalchemy import text
        for stmt in sql.split(";\n"):
            if stmt.strip():
                await conn.execute(text(stmt.rstrip(";")))
    _ok("webhook rows inserted into the Flagsmith database")
    return True


async def warehouse(api: Flagsmith, envs: list[dict]) -> None:
    for e in envs:
        try:
            existing = await api.list(f"/environments/{e['api_key']}/warehouse-connections/")
        except httpx.HTTPStatusError as ex:
            _warn(f"experimentation not enabled on this Flagsmith ({ex.response.status_code}); skipping warehouse for {e['name']}")
            return
        if existing:
            _ok(f"warehouse connection present for env {e['name']} ({existing[0].get('warehouse_type')}, {existing[0].get('status')})")
            continue
        r = await api.post(f"/environments/{e['api_key']}/warehouse-connections/",
                           {"warehouse_type": "postgres", "name": "Flagsmith database", "config": {"source": "flagsmith_database"}}, raise_=False)
        (_ok if r.status_code in (200, 201) else _bad)(f"warehouse connection for env {e['name']}: {r.status_code}")


async def verify_echo(api_base: str, env_key: str, sdk_key: str | None, timeout_s: float = 10.0) -> bool:
    """POST /identities/ as an SDK would; wait for the identity webhook to land in our DB."""
    probe = f"steroid-bootstrap-probe-{secrets.token_hex(3)}"
    t0 = datetime.now(UTC)
    async with httpx.AsyncClient(base_url=api_base.rstrip("/") + "/api/v1", timeout=15) as c:
        r = await c.post("/identities/", headers={"X-Environment-Key": sdk_key or env_key}, json={"identifier": probe, "traits": []})
        if r.status_code != 200:
            _bad(f"probe evaluation failed: {r.status_code} {r.text[:200]}")
            return False
    while (datetime.now(UTC) - t0).total_seconds() < timeout_s:
        row = await db.fetch_one("select received_at from identity_event where identity=:i", i=probe)
        if row:
            _ok(f"identity webhook echo received after {(row['received_at'] - t0).total_seconds():.2f}s")
            return True
        await asyncio.sleep(0.5)
    _bad(f"no identity webhook within {timeout_s:.0f}s — is flag-steroid reachable from Flagsmith at STEROID_PUBLIC_URL? run `steroid doctor`")
    return False


async def run(demo: bool, env_filter: str | None, print_sql: bool, skip_verify: bool) -> bool:
    s = settings()
    await db.apply_schema()
    if demo:
        await demo_account(s.flagsmith_api_url)
    secret = s.webhook_secret or secrets.token_urlsafe(24)
    if not s.webhook_secret:
        s.save_credentials(webhook_secret=secret)
    if not s.auth_header():
        _bad("no FLAGSMITH_MASTER_API_KEY and no demo credentials; set the key or run with --demo")
        return False
    api = Flagsmith()
    try:
        ok = True
        if demo:
            await seed_demo(api, s.credentials())
        for org in await api.organisations():
            envs = [e for p in await api.projects(org["id"]) for e in await api.environments(p["id"])]
            if env_filter:
                envs = [e for e in envs if env_filter in (e["api_key"], e["name"])]
            ok &= await wire_webhooks(api, org["id"], envs, s.steroid_public_url, secret, print_sql)
            await warehouse(api, envs)
            if ok and not skip_verify and envs:
                creds = s.credentials()
                ok &= await verify_echo(s.flagsmith_api_url, envs[0]["api_key"], creds.get("server_key"))
        return ok
    finally:
        await api.aclose()
