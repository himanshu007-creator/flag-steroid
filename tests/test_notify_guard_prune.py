"""Notify: transitions only, flap guard, diff text. Guard: parsers + unarmed path. Pruner: protects running windows and first exposures."""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from flag_steroid import config, db
from flag_steroid.guard import routes as guard
from flag_steroid.notify import slack
from flag_steroid.prune import pruner
from tests import synth

FX2 = Path(__file__).parent / "fixtures" / "2.295.2"


@pytest.fixture
async def clean(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    monkeypatch.setenv("FLAGSMITH_DATABASE_URL", db_url)
    monkeypatch.delenv("STEROID_SLACK_WEBHOOK_URL", raising=False)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute(synth.MIMIC_DDL)
    await db.execute("truncate check_state, guard_arm, guard_action, steroid_meta, fs_experiment, fs_feature, fs_environment, experimentation_sdkexperimentationevent, notify_deadletter")
    yield
    await db.engine().dispose()


def _report(status):
    return {"experiment": {"id": 1, "name": "Checkout button test", "status": "running"}, "checks": [{"name": "name_case", "status": status, "why": "w", "fix_hint": "f"}]}


async def test_transitions_fire_only_after_flap_runs(clean, monkeypatch):
    monkeypatch.setattr(slack, "FLAP_RUNS", 2)
    assert await slack.record_transitions(_report("PASS")) == []     # first sighting: baseline, no message
    assert await slack.record_transitions(_report("PASS")) == []     # steady
    assert await slack.record_transitions(_report("FAIL")) == []     # 1st run in new state: pending
    fired = await slack.record_transitions(_report("FAIL"))          # 2nd: fires
    assert [(t["from"], t["to"]) for t in fired] == [("PASS", "FAIL")]
    assert await slack.record_transitions(_report("FAIL")) == []     # steady again
    assert await slack.record_transitions(_report("PASS")) == []     # flap back: pending only
    assert await slack.record_transitions(_report("FAIL")) == []     # flapped: still FAIL recorded, pending reset by steady? no: counts as steady FAIL
    msg = slack.transition_message(fired[0])
    assert "PASS` → `FAIL" in msg["blocks"][1]["text"]["text"] and msg["blocks"][-1]["elements"][0]["url"].endswith("/experiments/1")


async def test_diff_message_and_no_target(clean):
    d = json.loads((FX2 / "flag_updated.json").read_text())["data"]
    change = {"event_type": "FLAG_UPDATED", "feature": "checkout_button", "feature_id": 1, "environment_id": 1, "changed_by": d["changed_by"], "changed_at": d["timestamp"],
              "previous_state": d["previous_state"], "new_state": d["new_state"], "env_key": "abc"}
    m = slack.diff_message(change, "http://localhost:8000", 1)
    assert "`control` on" in m["text"] and "→ `new_default` on" in m["text"] and "environment default" in m["text"]
    assert m["blocks"][1]["elements"][0]["url"] == "http://localhost:8000/project/1/environment/abc/features?feature=1"
    assert await slack.post({"text": "x"}) is False  # no target configured → logged, not sent, no dead-letter
    assert (await db.fetch_one("select count(*) as n from notify_deadletter"))["n"] == 0


def test_guard_parsers():
    am = {"receiver": "steroid", "alerts": [{"status": "firing", "labels": {"alertname": "ErrRate", "flagsmith_feature": "checkout_button"}, "annotations": {"summary": "5xx 12%"}},
                                             {"status": "resolved", "labels": {"flagsmith_feature": "dark_mode"}}]}
    hits = guard.parse(am)
    assert len(hits) == 1 and hits[0]["feature"] == "checkout_button" and hits[0]["source"] == "alertmanager" and "5xx 12%" in hits[0]["alert"]
    sentry = {"data": {"event": {"title": "ZeroDivisionError in checkout", "tags": [["flagsmith_feature", "checkout_button"], ["level", "error"]]}}}
    assert guard.parse(sentry)[0]["source"] == "sentry"
    assert guard.parse({"feature": "dark_mode", "alert": "manual"})[0]["source"] == "generic"
    assert guard.parse({"hello": "world"}) == []


async def test_guard_ignores_unarmed_and_records(clean):
    r = await guard.act({"feature": "checkout_button", "environment": None, "source": "generic", "alert": "test"})
    assert r["actions"][0]["result"] == "ignored: flag not armed"
    assert (await db.fetch_one("select result from guard_action"))["result"] == "ignored: flag not armed"


async def test_pruner_protects_running_window_and_first_exposure(clean):
    now = datetime.now(UTC)
    rows, _ = synth.rows(now=now)
    await db.execute(synth.INSERT, rows=rows)
    old = [{**rows[0], "timestamp": now - timedelta(days=40), "identifier": "ancient"}]
    await db.execute(synth.INSERT, rows=old)
    await db.execute("insert into fs_feature (id, project_id, name) values (1, 1, 'checkout_button')")
    await db.execute("insert into fs_experiment (id, environment_id, feature_id, name, status, started_at) values (1, 1, 1, 'x', 'running', :s)", s=now - timedelta(hours=2))
    p = await pruner.plan(keep_days=30)
    assert p["older_than_days"] == 1 and p["duplicate_exposures"] == 0  # every duplicate sits inside the running window → protected
    assert p["protected_windows"][0]["feature"] == "checkout_button"
    await db.execute("update fs_experiment set status = 'completed', ended_at = :e", e=now - timedelta(hours=1, minutes=30))
    p = await pruner.plan(keep_days=30)
    assert p["duplicate_exposures"] > 0
    n = await pruner.execute(p["ids"])
    assert n == p["total_rows"]
    left = await db.fetch_one("select count(*) as n from experimentation_sdkexperimentationevent where identifier = 'gen-0000' and event = '$flag_exposure'")
    assert left["n"] == 1  # first exposure kept
