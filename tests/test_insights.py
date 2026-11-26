"""why-ladder is a lookup; value changes get a cause and survive out-of-order delivery."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from flag_steroid import config, db
from flag_steroid.insights import value_change, why


def test_ladder_prefers_flagsmith_reason_and_falls_back():
    assert why.ladder({"reason": "TARGETING_MATCH; segment=experiment-1-rollout", "feature_segment": 1})["label"] == "segment override `experiment-1-rollout`"
    assert why.ladder({"reason": "SPLIT; weight=50.0", "percentage_allocation": 50.0})["label"] == "percentage split (50.0 %)"
    assert why.ladder({"reason": "STATIC"})["rung"] == "default"
    old = why.ladder({"feature_segment": 3, "identity": None}, segments=[{"name": "pro_users", "member": True}, {"name": "beta", "member": False}])
    assert old["rung"] == "segment_override" and old["segment"] == "pro_users" and not old["from_flagsmith"]
    assert why.ladder({"identity": 42})["rung"] == "identity_override"
    assert why.ladder({})["label"] == "environment default"


@pytest.fixture
async def clean(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate identity_event, flag_change, audit_event, identity_value_change")
    yield
    await db.engine().dispose()


async def _ev(ts, identity, value, traits, reason, segs=None, fs=None, k=0):
    await db.execute("insert into identity_event (received_at, environment_id, identity, body_hash, received_minute, traits, segments, flags, in_experiments) values "
                     "(:t, 1, :i, decode(md5(:i || cast(:t as text)), 'hex'), :m, cast(:tr as jsonb), cast(:sg as jsonb), cast(:fl as jsonb), '{}')",
                     t=ts, i=identity, m=int(ts.timestamp()) // 60 + k, tr=json.dumps(traits), sg=json.dumps(segs or []),
                     fl=json.dumps([{"feature": "checkout_button", "value": value, "reason": reason, "feature_segment": fs, "identity": None}]))


async def test_trait_then_config_causes_order_insensitive(clean):
    t0 = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    await _ev(t0, "ana", "off", {"plan": "free"}, "STATIC")
    # 10:05 config change: default flipped to "on"
    await db.execute("insert into flag_change (event_type, feature_id, feature, environment_id, changed_at, previous_state, new_state, received_at) values "
                     "('FLAG_UPDATED', 1, 'checkout_button', 1, :t, '{}', '{\"feature_state_value\": \"on\"}', :t)", t=t0 + timedelta(minutes=5))
    # deliver the LATER event first (12:00, trait flip → segment override), then the 10:10 one (config flip)
    await _ev(t0 + timedelta(hours=2), "ana", "pro_variant", {"plan": "pro"}, "TARGETING_MATCH; segment=pro_users", [{"name": "pro_users", "member": True}], fs=3)
    await value_change.rebuild(1, "ana")
    await _ev(t0 + timedelta(minutes=10), "ana", "on", {"plan": "free"}, "STATIC")
    await value_change.rebuild(1, "ana")
    tl = await value_change.timeline(1, "ana")
    assert [(r["old_value"], r["new_value"], r["cause"]) for r in tl] == [("off", "on", "config"), ("on", "pro_variant", "trait")]
    assert tl[0]["cause_ref"] == str((await db.fetch_one("select id from flag_change"))["id"]) and "FLAG_UPDATED" in tl[0]["evidence"]
    assert tl[1]["cause_ref"] == "plan" and "'free' → 'pro'" in tl[1]["evidence"]
    assert await value_change.rebuild(1, "ana") == 2  # idempotent


async def test_unknown_when_nothing_observed(clean):
    t0 = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    await _ev(t0, "bo", "a", {}, "SPLIT; weight=50.0")
    await _ev(t0 + timedelta(minutes=1), "bo", "b", {}, "SPLIT; weight=50.0", k=1)
    await value_change.rebuild(1, "bo")
    (row,) = await value_change.timeline(1, "bo")
    assert row["cause"] == "unknown"
