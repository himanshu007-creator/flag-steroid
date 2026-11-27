"""The MCP server is a public contract: tool names, their shape, and the promise that nothing writes.

Renaming a tool or letting one return a quarter of a megabyte breaks every agent pointed at it, and neither
shows up in the UI, so it has to be pinned here.
"""
import json

import pytest

from flag_steroid import config, db
from flag_steroid.mcp_server import HISTORY_LIMIT, _trim, server

# the names an agent configuration may already depend on
PUBLISHED = {
    "list_environments", "why_this_value", "identity_state", "flag_report", "list_flags",
    "segment_reach", "trait_inventory", "what_if", "flag_debt", "environment_drift",
    "recent_changes", "list_experiments", "check_experiment", "health", "propose_flag_change",
}


@pytest.fixture
async def seeded(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate fs_environment, fs_feature, fs_feature_state, identity_event")
    await db.execute("insert into fs_environment (id, api_key, name, project_id, project_name) values (1, 'k', 'Development', 1, 'p')")
    await db.execute("insert into fs_feature (id, project_id, name) values (1, 1, 'dark_mode')")
    await db.execute("insert into fs_feature_state (environment_id, feature_id, enabled, value, segment_overrides) values (1, 1, true, 'on', 0)")
    yield
    await db.engine().dispose()


async def call(name: str, **args) -> dict:
    res = await server.call_tool(name, args)
    assert not getattr(res, "isError", False), f"{name} errored: {res}"
    if getattr(res, "structured_content", None):
        return res.structured_content
    return json.loads(res.content[0].text)


async def test_every_published_tool_is_still_registered():
    names = {t.name for t in await server.list_tools()}
    assert PUBLISHED <= names, f"a published tool was renamed or removed: {PUBLISHED - names}"


async def test_every_tool_describes_itself():
    for t in await server.list_tools():
        assert t.description and len(t.description) > 40, f"{t.name} needs a description an agent can route on"


def test_trim_keeps_the_recent_slice_and_admits_what_it_dropped():
    assert _trim([]) == {"items": [], "total": 0}
    small = _trim([1, 2, 3])
    assert small == {"items": [1, 2, 3], "total": 3} and "truncated" not in small
    big = _trim(list(range(200)))
    assert big["total"] == 200 and len(big["items"]) == HISTORY_LIMIT
    assert big["items"][-1] == 199, "the most recent entries are the ones worth keeping"
    assert "truncated" in big


async def test_propose_flag_change_never_writes(seeded):
    out = await call("propose_flag_change", feature="dark_mode", env=1, enabled=False)
    assert out["wrote_anything"] is False
    assert out["current"]["value"] == "on", "the flag must be untouched"
    assert out["confirm_at"].endswith("/flags/dark_mode?env=1"), "a human needs somewhere to go"
    state = await db.fetch_one("select enabled, value from fs_feature_state where environment_id = 1 and feature_id = 1")
    assert state["enabled"] is True and state["value"] == "on"


async def test_propose_flag_change_flags_production(seeded):
    await db.execute("update fs_environment set name = 'Production' where id = 1")
    out = await call("propose_flag_change", feature="dark_mode", env=1, enabled=False)
    assert out["warning"] and "production" in out["warning"]


async def test_unknown_flag_is_an_explained_error_not_a_crash(seeded):
    out = await call("propose_flag_change", feature="no_such_flag", env=1)
    assert "error" in out and "no_such_flag" in out["error"]


async def test_what_if_rejects_an_operator_flagsmith_does_not_have(seeded):
    out = await call("what_if", conditions=[{"property": "plan", "operator": "SOUNDS_LIKE", "value": "pro"}], env=1)
    assert "error" in out and "supported" in out, "an agent should be told the valid operators"
    assert "EQUAL" in out["supported"]


async def test_env_accepts_a_name_as_well_as_an_id(seeded):
    by_name = await call("list_flags", env="Development")
    by_id = await call("list_flags", env=1)
    assert by_name["environment"] == by_id["environment"] == 1
