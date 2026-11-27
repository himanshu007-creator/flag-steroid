"""Gate for every check: our results SQL must reproduce Flagsmith's numbers on the spike's synthetic set."""
from datetime import UTC, datetime, timedelta

import pytest

from flag_steroid import config, db
from flag_steroid.checks import results_sql
from tests import synth


@pytest.fixture
async def events(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.execute(synth.MIMIC_DDL)
    await db.execute("truncate experimentation_sdkexperimentationevent")
    now = datetime.now(UTC)
    rows, stats = synth.rows(now=now)
    await db.execute(synth.INSERT, rows=rows)
    yield now, stats
    await db.engine().dispose()


async def test_results_reconcile_with_flagsmith(events):
    now, stats = events
    r = await results_sql.results("envkey", "checkout_button", ["purchase"], started_at=now - timedelta(hours=4), ended_at=None, eng=db.engine())
    assert r["variants"]["control"] == {"n": 150, "sum": 11, "converters": 11}
    assert r["variants"]["variant_a"] == {"n": 155, "sum": 19, "converters": 19}
    assert r["excluded_identities"] == 5
    # what Flagsmith silently dropped on this set, which the checks will surface
    assert stats["conv_ok"] == 30 and stats["conv_wrongcase"] == 4 and stats["pre_exposure"] == 5 and stats["orphan"] == 5


async def test_window_excludes_pre_start_and_post_end(events):
    now, _ = events
    r = await results_sql.results("envkey", "checkout_button", ["purchase"], started_at=now + timedelta(minutes=1), ended_at=None, eng=db.engine())
    assert r["variants"] == {} and r["excluded_identities"] == 0
    r = await results_sql.results("envkey", "checkout_button", ["purchase"], started_at=now - timedelta(hours=4), ended_at=now - timedelta(hours=4), eng=db.engine())
    assert r["variants"] == {}
