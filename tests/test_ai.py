"""AI is read-only and always has a twin: no key \u2192 twin only; key \u2192 narration grounded on the same data.

Since v0.4 the assistant does not keep its own tool list: it calls the MCP registry, so these tests pin the
shared contract and would catch the UI and an external agent drifting apart."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flag_steroid import config, db
from flag_steroid.ai import provider, routes


@pytest.fixture
async def app(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    monkeypatch.delenv("STEROID_AI_KEY", raising=False)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate fs_experiment, fs_feature, identity_event")
    await db.execute("insert into fs_feature (id, project_id, name) values (1, 1, 'checkout_button')")
    await db.execute("insert into fs_experiment (id, environment_id, feature_id, name, status) values (1, 1, 1, 'Checkout button test', 'running')")
    a = FastAPI()
    a.include_router(routes.router)
    yield a
    await db.engine().dispose()


def test_ai_config_from_headers(monkeypatch):
    monkeypatch.delenv("STEROID_AI_KEY", raising=False)
    assert provider.AIConfig.from_headers({}) is None
    c = provider.AIConfig.from_headers({"x-ai-key": "k", "x-ai-provider": "OpenAI", "x-ai-model": "m"})
    assert (c.provider, c.model) == ("openai", "m")


def test_fuzzy_twin():
    items = [("experiment Checkout button test", "experiment", "/experiments/1"), ("identity ana", "identity", "/identity/ana"), ("Doctor", "page", "/doctor")]
    assert routes.fuzzy("checkout", items)[0]["href"] == "/experiments/1"
    assert routes.fuzzy("ana", items)[0]["kind"] == "identity"


async def test_ask_without_key_is_search_and_with_key_routes_to_tool(app, monkeypatch):
    calls = []

    async def fake_complete(cfg, user, system=provider.SYSTEM, max_tokens=400):
        calls.append(system[:40])
        if "Pick ONE tool" in system:
            return '{"tool": "list_experiments", "args": {}}', {}
        assert "Checkout button test" in user  # the answer prompt carries the tool result
        return "One experiment, running, not yet checked.", {"input": 10, "output": 5, "model": "fake"}

    monkeypatch.setattr(routes, "complete", fake_complete)
    with TestClient(app) as c:
        r = c.post("/ai/ask", json={"q": "checkout", "env": 1}).json()
        assert r["mode"] == "search" and {m["kind"] for m in r["matches"][:2]} == {"experiment", "flag"}
        r = c.post("/ai/ask", json={"q": "which experiments are running?", "env": 1}, headers={"X-AI-Key": "k"}).json()
        assert r["mode"] == "ai" and r["tool"] == "list_experiments" and "running" in r["answer"] and len(calls) == 2


async def test_run_tool_unknown_names_the_alternatives(app):
    out = await routes.run_tool("nope", {}, 1)
    assert "error" in out and "identity_state" in out["available"]


async def test_run_tool_delegates_to_mcp_and_survives_a_missing_identity(app):
    d = await routes.run_tool("identity_state", {"identifier": "ghost"}, 1)
    assert d["state"] is None and d["changes"]["items"] == [] and d["changes"]["total"] == 0
    assert d["environment"] == 1  # the env is injected from the page, not the question


async def test_the_assistant_and_mcp_share_one_registry(app):
    from flag_steroid.mcp_server import server

    catalog = await routes.tool_catalog()
    assert {t.name for t in await server.list_tools()} == set(catalog)
    assert "propose_flag_change" in catalog
