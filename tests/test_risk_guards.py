"""Risk score bands and guards: each guard fires on its scenario and stays quiet otherwise."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from flag_steroid import config, db
from flag_steroid.guard import rules
from flag_steroid.insights import risk


@pytest.fixture
async def clean(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate fs_environment, fs_segment, identity_event, flag_eval_hourly, flag_change, guard_event")
    await db.execute("insert into fs_environment (id, api_key, name, project_id) values (1, 'stg', 'Staging', 1), (2, 'prd', 'Production', 1)")
    yield
    await db.engine().dispose()


async def _traffic(env, feature, idents, hours_ago=0.5):
    t = datetime.now(UTC) - timedelta(hours=hours_ago)
    flags = json.dumps([{"feature": feature, "value": "off", "reason": "DEFAULT"}])
    await db.execute("insert into identity_event (received_at, environment_id, identity, body_hash, received_minute, traits, segments, flags, in_experiments) values "
                     "(:t, :e, :i, decode(md5(:i || cast(:e as text)), 'hex'), :m, '{}', '[]', cast(:fl as jsonb), '{}')",
                     rows=[{"t": t, "e": env, "i": f"u{k}", "m": int(t.timestamp()) // 60 + k, "fl": flags} for k in range(idents)])
    await db.execute("insert into flag_eval_hourly (environment_id, feature, value, reason_kind, hour, evaluations) values (:e, :f, 'off', 'default', date_trunc('hour', :t), :n)", e=env, f=feature, t=t, n=idents * 10)


def _change(env, at, old_enabled, new_enabled, old_v="off", new_v="on", event="FLAG_UPDATED", segment=None):
    return {"id": None, "feature": "checkout", "feature_id": 1, "environment_id": env, "changed_by": "sam", "changed_at": at, "event_type": event,
            "previous_state": {"enabled": old_enabled, "feature_state_value": old_v}, "new_state": {"enabled": new_enabled, "feature_state_value": new_v, "feature_segment": segment}}


def test_off_hours():
    assert risk.off_hours(datetime(2026, 11, 28, 20, 47, tzinfo=UTC))      # 02:17 IST Saturday
    assert not risk.off_hours(datetime(2026, 11, 26, 6, 0, tzinfo=UTC))    # 11:30 IST Thursday


async def test_risk_bands(clean):
    quiet = await risk.score(_change(1, datetime(2026, 11, 26, 6, 0, tzinfo=UTC), True, True, "a", "b"))
    assert quiet["band"] == "low"
    await _traffic(2, "checkout", 60)
    hot = await risk.score(_change(2, datetime.now(UTC), False, True))
    assert hot["parts"]["blast"] == 25 and hot["parts"]["flip"] == 15 and hot["parts"]["prod"] == 10 and "production" in hot["why"]
    assert hot["score"] >= 50 and hot["band"] in ("medium", "high") and hot["score"] <= 100


async def test_guards_fire_and_stay_quiet(clean):
    now = datetime.now(UTC)
    await _traffic(2, "checkout", 40)
    ev = await rules.on_change(_change(2, now, False, True))
    names = {e.guard for e in ev}
    assert "rollout_surge" in names and "offhours_unstaged" in names      # prod, no staging change, everyone at once
    assert "shape_change" not in names
    # staged first, business hours → quieter
    await db.execute("insert into flag_change (event_type, feature_id, feature, environment_id, changed_at, previous_state, new_state, received_at) values ('FLAG_UPDATED', 1, 'checkout', 1, :t, '{}', '{}', :t)", t=now - timedelta(hours=1))
    biz = datetime(2026, 11, 26, 6, 0, tzinfo=UTC)
    ev = await rules.on_change(_change(2, biz, True, True, "on", "on"))
    assert {e.guard for e in ev} <= {"offhours_unstaged"} and not any(e.guard == "rollout_surge" for e in ev)
    ev = await rules.on_change(_change(1, now, True, True, "300", "300", segment=None) | {"new_state": {"enabled": True, "feature_state_value": 300}})
    assert any(e.guard == "shape_change" and "numeric-string → number" in e.text for e in ev)
    ev = await rules.on_change(_change(2, now, True, False, event="FLAG_DELETED"))
    assert any(e.guard == "hot_delete" for e in ev)
    await rules.record(ev, None)
    assert (await db.fetch_one("select count(*) as n from guard_event"))["n"] == len(ev)
