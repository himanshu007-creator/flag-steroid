"""The CLI is the other half of the product and had no tests at all.

These pin the things a script or a CI job depends on: that every documented command exists, that `check`
uses its exit code as a signal, and that `--json` really is machine-readable.
"""
import json

import pytest
from typer.testing import CliRunner

from flag_steroid import config, db
from flag_steroid.cli import app

runner = CliRunner()

DOCUMENTED = ["serve", "bootstrap", "doctor", "check", "identity", "why", "demo-fix", "prune",
              "explain", "stale", "replay", "combos", "sync", "mcp", "notify"]


@pytest.fixture
async def seeded(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate fs_environment, fs_feature, identity_event, flag_eval_hourly")
    await db.execute("insert into fs_environment (id, api_key, name, project_id, project_name) values (1, 'k', 'Development', 1, 'p')")
    await db.execute("insert into fs_feature (id, project_id, name, created_at) values (1, 1, 'dark_mode', now() - interval '40 days')")
    yield
    await db.engine().dispose()


def test_every_documented_command_exists():
    out = runner.invoke(app, ["--help"])
    assert out.exit_code == 0
    missing = [c for c in DOCUMENTED if c not in out.stdout]
    assert not missing, f"README documents commands the CLI does not have: {missing}"


@pytest.mark.parametrize("cmd", DOCUMENTED)
def test_each_command_has_help(cmd):
    out = runner.invoke(app, [cmd, "--help"])
    assert out.exit_code == 0, f"`steroid {cmd} --help` failed: {out.output[:200]}"


def test_mcp_command_is_wired_to_the_server():
    """`steroid mcp` must reach the stdio transport; running it would block, so check the wiring."""
    from flag_steroid import mcp_server

    assert callable(mcp_server.stdio) and callable(mcp_server.http_app)
    out = runner.invoke(app, ["mcp", "--help"])
    assert out.exit_code == 0 and "stdio" in out.stdout.lower()


def test_stale_is_json_parseable_for_scripts(seeded):
    out = runner.invoke(app, ["stale", "--env", "1", "--json"])
    assert out.exit_code == 0, out.output
    json.loads(out.stdout)  # raises if the command ever prints anything alongside the payload


def test_doctor_json_is_a_list_of_checks(seeded):
    out = runner.invoke(app, ["doctor", "--json"])
    rows = json.loads(out.stdout)
    assert isinstance(rows, list) and rows
    assert {"name", "status", "detail"} <= set(rows[0])
    assert all(r["status"] in {"PASS", "WARN", "FAIL", "SKIP"} for r in rows)


def test_doctor_exit_code_reports_failure(seeded):
    """CI depends on this: a FAIL row must make the process exit non-zero."""
    out = runner.invoke(app, ["doctor"])
    rows = json.loads(runner.invoke(app, ["doctor", "--json"]).stdout)
    expected = 1 if any(r["status"] == "FAIL" for r in rows) else 0
    assert out.exit_code == expected


def test_identity_that_was_never_seen_exits_one_with_a_reason(seeded):
    """Not-found is a non-zero exit, like grep, so a script can branch on it. It must still explain itself."""
    out = runner.invoke(app, ["identity", "nobody-here", "--env", "1"])
    assert out.exit_code == 1
    assert "no evaluations seen" in out.stdout and "nobody-here" in out.stdout
    assert not isinstance(out.exception, Exception) or isinstance(out.exception, SystemExit), "exit, not traceback"


def test_identity_json_stays_parseable_when_nothing_was_seen(seeded):
    """--json is for machines, so a miss has to be valid JSON rather than a yellow sentence and exit 1."""
    out = runner.invoke(app, ["identity", "nobody-here", "--env", "1", "--json"])
    assert out.exit_code == 0
    d = json.loads(out.stdout)
    assert d["identity"] == "nobody-here" and d["state"] is None and d["changes"] == []
