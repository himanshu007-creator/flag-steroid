"""Hourly rollup, flag cards, debt verdicts and drift on a tiny synthetic environment."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from flag_steroid import config, db
from flag_steroid.insights import aggregates


@pytest.fixture
async def world(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    monkeypatch.setattr(aggregates, "MIN_DEBT_DAYS", 0)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate fs_environment, fs_feature, fs_feature_state, fs_segment, fs_experiment, identity_event, flag_eval_hourly, flag_change, identity_value_change")
    await db.execute("insert into fs_environment (id, api_key, name, project_id) values (1, 'dev', 'Development', 1), (2, 'prd', 'Production', 1)")
    await db.execute("insert into fs_feature (id, project_id, name, type, created_at) values (1, 1, 'checkout', 'MULTIVARIATE', now() - interval '30 days'), (2, 1, 'legacy', 'STANDARD', now() - interval '200 days'), (3, 1, 'ghost', 'STANDARD', now() - interval '90 days')")
    now = datetime.now(UTC)
    rows = []
    for k in range(20):
        flags = [{"feature": "checkout", "value": "a" if k % 2 else "b", "reason": "SPLIT; weight=50.0", "percentage_allocation": 50.0},
                 {"feature": "legacy", "value": "on", "reason": "DEFAULT"}]
        rows.append({"environment_id": 1, "identity": f"u{k}", "received_at": now - timedelta(minutes=k), "flags": json.dumps(flags)})
    await aggregates.rollup(rows)
    await db.execute("insert into identity_event (received_at, environment_id, identity, body_hash, received_minute, traits, segments, flags, in_experiments) values "
                     "(:t, 1, :i, decode(md5(:i), 'hex'), :m, cast(:tr as jsonb), '[]', cast(:fl as jsonb), '{}')",
                     rows=[{"t": r["received_at"], "i": r["identity"], "m": k, "tr": json.dumps({"plan": "pro" if k % 4 == 0 else "free"}), "fl": r["flags"]} for k, r in enumerate(rows)])
    await db.execute("insert into fs_feature_state (environment_id, feature_id, enabled, value, segment_overrides, synced_at) values (1, 1, true, 'b', 1, now()), (2, 1, true, 'b', 0, now()), (1, 2, true, 'on', 0, now()), (2, 2, false, 'off', 0, now())")
    yield now
    await db.engine().dispose()


async def test_rollup_and_cards(world):
    hourly = await db.fetch_all("select feature, value, reason_kind, sum(evaluations) as n from flag_eval_hourly group by 1,2,3 order by 1,2")
    assert {(r["feature"], r["value"], r["reason_kind"], int(r["n"])) for r in hourly} == {("checkout", "a", "split", 10), ("checkout", "b", "split", 10), ("legacy", "on", "default", 20)}
    cards = {c["name"]: c for c in await aggregates.flag_cards(1)}
    assert cards["checkout"]["share"][0][2] == 50 and cards["checkout"]["kinds"] == {"split": 20} and cards["checkout"]["load_bearing"]
    assert cards["legacy"]["share"] == [("on", 20, 100)] and cards["ghost"]["status"] == "inactive" and cards["checkout"]["status"] in ("active", "new")


async def test_debt_verdicts(world):
    v = {r["name"]: r for r in await aggregates.debt(1, days=30)}
    assert v["legacy"]["verdict"] == "REMOVE" and "hardcode `on`" in v["legacy"]["fix"]
    assert v["ghost"]["verdict"] == "INACTIVE" and v["checkout"]["verdict"] == "ACTIVE"
    await db.execute("insert into flag_change (event_type, feature_id, feature, environment_id, changed_at, previous_state, new_state, received_at) values "
                     "('FLAG_UPDATED', 2, 'legacy', 1, now() - interval '1 day', '{\"enabled\": true, \"feature_state_value\": \"off\"}', '{\"enabled\": true, \"feature_state_value\": \"on\"}', now())")
    v = {r["name"]: r for r in await aggregates.debt(1, days=30)}
    assert v["legacy"]["verdict"] == "PERMANENT?"


async def test_drift_and_whatif(world):
    d = await aggregates.drift(1)
    assert d["drifted"] == 2 and {r["feature"] for r in d["rows"] if r["drifted"]} == {"checkout", "legacy"}
    w = await aggregates.whatif(1, [{"property": "plan", "operator": "EQUAL", "value": "pro"}])
    assert w["total"] == 20 and w["matches"] == 5 and len(w["sample"]) == 5
