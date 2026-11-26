"""Run the 8 checks for one experiment, reconcile with Flagsmith's numbers, persist the report."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime

from .. import db
from . import context, experiment, results_sql
from .registry import CHECKS, CheckResult

RANK = {"PASS": 0, "SKIP": 0, "WARN": 1, "FAIL": 2}


async def run(exp: int | str, ctx: context.ExperimentContext | None = None, persist: bool = True) -> dict:
    ctx = ctx or await context.load(exp)
    results: list[CheckResult] = []
    for name in experiment.ORDER:
        try:
            results.append(await CHECKS[name](ctx))
        except Exception as e:  # one broken check never hides the other seven
            results.append(CheckResult(name, "WARN", f"check could not run: {type(e).__name__}: {str(e)[:160]}"))
    ours = await results_sql.results(ctx.env_key, ctx.feature, ctx.metric_events, ctx.started_at, ctx.ended_at, ctx.eng(), ctx.events_table) if ctx.started_at else None
    status = max((r.status for r in results), key=lambda s: RANK.get(s, 0))
    report = {"experiment": {"id": ctx.id, "name": ctx.name, "status": ctx.status, "feature": ctx.feature, "environment": ctx.env_key,
                             "started_at": ctx.started_at.isoformat() if ctx.started_at else None, "metric_events": ctx.metric_events},
              "ran_at": datetime.now(UTC).isoformat(), "status": status, "checks": [asdict(r) for r in results],
              "steroid_numbers": ours, "flagsmith_numbers": await _flagsmith_numbers(ctx.id)}
    if persist:
        await db.execute("insert into check_run (experiment_id, ran_at, status, report) values (:x, now(), :s, cast(:r as jsonb))", x=ctx.id, s=status, r=json.dumps(report, default=str))
        from ..notify import slack

        try:
            await slack.notify_report(report)
        except Exception:
            import logging

            logging.getLogger("steroid.notify").exception("transition notify failed")
    return report


async def _flagsmith_numbers(exp_id: int) -> dict | None:
    """Flagsmith's last stored results for the same experiment (synced from GET …/results/), so the README can show both columns."""
    row = await db.fetch_one("select results from fs_experiment where id = :x", x=exp_id)
    if not row or not row["results"]:
        return None
    res = row["results"] if isinstance(row["results"], dict) else json.loads(row["results"])
    payload = (res.get("results") or res).get("payload") or {}
    metrics = payload.get("metrics") or []
    ex = await db.fetch_one("select exposures from fs_experiment where id = :x", x=exp_id)
    exp = (ex or {}).get("exposures")
    exp = exp if isinstance(exp, dict) or exp is None else json.loads(exp)
    excluded = (((exp or {}).get("exposures") or exp or {}).get("payload") or {}).get("excluded_identities")
    return {"variants": {k: {"n": v.get("n"), "sum": int(v.get("sum") or 0)} for k, v in (metrics[0].get("variants") or {}).items()} if metrics else {},
            "excluded_identities": excluded, "srm_p_value": payload.get("srm_p_value"), "as_of": (res.get("results") or res).get("as_of")}
