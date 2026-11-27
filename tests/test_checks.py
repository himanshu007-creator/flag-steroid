"""Every check: one broken scenario → FAIL/WARN, one healthy scenario → PASS, on the seed-42 synthetic set."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from flag_steroid import config, db, stats
from flag_steroid.checks import experiment as ck
from flag_steroid.checks import runner
from flag_steroid.checks.context import ExperimentContext
from tests import synth


def test_stats_reference_values():
    assert abs(stats.chi2_sf(3.841459, 1) - 0.05) < 1e-5
    assert abs(stats.chi2_sf(5.991465, 2) - 0.05) < 1e-5
    assert abs(stats.norm_cdf(1.959964) - 0.975) < 1e-6
    assert stats.srm_p_value({"a": 150, "b": 155}, {"a": 0.5, "b": 0.5}) > 0.5
    assert stats.srm_p_value({"a": 150, "b": 155}, {"a": 0.9, "b": 0.1}) < 1e-6
    assert stats.srm_p_value({"a": 3, "b": 4}, {"a": 0.5, "b": 0.5}) is None


@pytest.fixture
async def ctx(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute(synth.MIMIC_DDL)
    await db.execute("truncate experimentation_sdkexperimentationevent, identity_event, flag_change, fs_segment, fs_environment, check_run")
    now = datetime.now(UTC)
    rows, _ = synth.rows(now=now)
    await db.execute(synth.INSERT, rows=rows)
    await db.execute("insert into fs_environment (id, api_key, name, project_id) values (1, 'envkey', 'Development', 1)")
    yield ExperimentContext(id=1, name="Checkout button test", status="running", environment_id=1, env_key="envkey", feature_id=1, feature="checkout_button",
                            started_at=now - timedelta(hours=4), ended_at=None, metric_events=["purchase"],
                            mv_options=[{"id": 1, "feature_id": 1, "key": "variant_a"}], split={"variant_a": 0.5, "control": 0.5},
                            events_engine=db.engine())
    await db.engine().dispose()


async def test_variant_key(ctx):
    assert (await ck.variant_key(ctx)).status == "PASS"
    ctx.mv_options = [{"id": 1, "feature_id": 1, "key": None}]
    r = await ck.variant_key(ctx)
    assert r.status == "FAIL" and "drop every exposure" in r.why


async def test_metric_alive(ctx):
    assert (await ck.metric_alive(ctx)).status == "PASS"
    ctx.metric_events = ["signup"]
    assert (await ck.metric_alive(ctx)).status == "FAIL"


async def test_name_case(ctx):
    r = await ck.name_case(ctx)
    assert r.status == "FAIL" and "`Purchase` ×4" in r.why
    await db.execute("delete from experimentation_sdkexperimentationevent where event = 'Purchase'")
    assert (await ck.name_case(ctx)).status == "PASS"


async def test_orphans(ctx):
    r = await ck.orphans(ctx)
    assert r.status == "FAIL" and r.evidence["orphan"] == 5 and r.evidence["pre_exposure"] == 5
    await db.execute("delete from experimentation_sdkexperimentationevent where identifier like 'orphan-%' or identifier like 'pre-%'")
    assert (await ck.orphans(ctx)).status == "PASS"


async def test_dup_exposures(ctx):
    r = await ck.dup_exposures(ctx)
    assert r.status == "PASS" and 1.9 < r.evidence["ratio"] <= 2.0
    dup = [{"environment_key": "envkey", "event": "$flag_exposure", "feature_name": "checkout_button", "timestamp": ctx.started_at + timedelta(minutes=1),
            "collected_at": ctx.started_at, "identifier": "gen-0000", "value": "control", "traits": None, "metadata": None}] * 3000
    await db.execute(synth.INSERT, rows=dup)
    assert (await ck.dup_exposures(ctx)).status == "FAIL"


async def _identity_rows(ctx, n, feature_segment=1):
    flags = json.dumps([{"feature": "checkout_button", "feature_id": 1, "value": "control", "feature_segment": feature_segment, "identity": None}])
    await db.execute("insert into identity_event (received_at, environment_id, identity, body_hash, received_minute, traits, segments, flags, in_experiments) "
                     "values (now(), 1, :i, decode(md5(:i), 'hex'), :m, '{}', cast(:segs as jsonb), cast(:flags as jsonb), :x)",
                     rows=[{"i": f"user-{k}", "m": k, "segs": json.dumps([{"id": 1, "name": "experiment-1-rollout", "member": True}]), "flags": flags, "x": [1]} for k in range(n)])


async def test_stuck_override(ctx):
    await _identity_rows(ctx, 7)
    assert (await ck.stuck_override(ctx)).status == "PASS"  # running: the override is the intended path
    ctx.status = "paused"
    r = await ck.stuck_override(ctx)
    assert r.status == "FAIL" and "7 identities" in r.why and "#9120" in r.fix_hint
    ctx.status = "running"
    await db.execute("insert into flag_change (event_type, feature_id, feature, environment_id, changed_at, previous_state, new_state, received_at) values "
                     "('FLAG_UPDATED', 1, 'checkout_button', 1, now(), '{}', '{\"feature_state_value\": \"new_default\", \"feature_segment\": null, \"identity\": null}', now())")
    r = await ck.stuck_override(ctx)
    assert r.status == "WARN" and "new_default" in r.why


async def test_dead_config(ctx):
    assert (await ck.dead_config(ctx)).status == "PASS"
    ctx.split = {"variant_a": 0.3, "variant_b": 0.2, "control": 0.5}
    await db.execute("insert into fs_segment (id, project_id, name) values (9, 1, 'beta_users')")
    await _identity_rows(ctx, 3)
    r = await ck.dead_config(ctx)
    assert r.status == "WARN" and "variant_b" in r.why and "beta_users" in r.why


async def test_split_drift(ctx):
    r = await ck.split_drift(ctx)
    assert r.status == "PASS" and r.evidence["observed"] == {"control": 150, "variant_a": 155}
    ctx.split = {"variant_a": 0.1, "control": 0.9}
    assert (await ck.split_drift(ctx)).status == "FAIL"


async def test_runner_report(ctx):
    report = await runner.run(1, ctx=ctx)
    assert [c["name"] for c in report["checks"]] == ck.ORDER and report["status"] == "FAIL"
    assert report["steroid_numbers"]["variants"]["control"] == {"n": 150, "sum": 11, "converters": 11}
    assert (await db.fetch_one("select count(*) as n from check_run"))["n"] == 1
