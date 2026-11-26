"""The 8 grounded checks (D31). Each returns a CheckResult; numbers come from the same table Flagsmith reads, through
results_sql for anything Flagsmith also computes. Tone: Flagsmith gaps are "pending", never "broken"."""
from __future__ import annotations

from datetime import timedelta

from .. import db, stats
from . import results_sql
from .context import CONTROL, ExperimentContext
from .registry import CheckResult, check

W = "e.environment_key = :env_key and e.timestamp >= cast(:t0 as timestamptz) and e.timestamp < cast(:t1 as timestamptz)"


def _p(ctx: ExperimentContext) -> dict:
    return {"env_key": ctx.env_key, "t0": ctx.started_at, "t1": ctx.window_end, "feature": ctx.feature, "metric_events": ctx.metric_events}


async def _q(ctx: ExperimentContext, sql: str, **extra) -> list[dict]:
    return await db.fetch_all(sql.format(t=ctx.events_table), ctx.eng(), **{**_p(ctx), **extra})


@check("variant_key")
async def variant_key(ctx: ExperimentContext) -> CheckResult:
    missing = [o for o in ctx.mv_options if not o.get("key")]
    if missing:
        ids = ", ".join(str(o["id"]) for o in missing)
        return CheckResult("variant_key", "FAIL", f"{len(missing)} multivariate option(s) without a key (ids {ids}); SDKs drop every exposure for those arms",
                           f"Set a key on option {ids} (PUT /projects/{{p}}/features/{ctx.feature_id}/mv-options/{{id}}/ with the full body, or SQL). PATCH 500s on 2.295.2 (#8901).",
                           {"options_without_key": [o["id"] for o in missing]})
    return CheckResult("variant_key", "PASS", f"all {len(ctx.mv_options)} multivariate option(s) have a key", evidence={"keys": [o["key"] for o in ctx.mv_options]})


@check("metric_alive")
async def metric_alive(ctx: ExperimentContext, hours: int = 24) -> CheckResult:
    if not ctx.metric_events:
        return CheckResult("metric_alive", "FAIL", "experiment has no metric", "Add a metric to the experiment; results stay empty without one")
    rows = await _q(ctx, f"select e.event, count(*) as n, max(e.timestamp) as last from {{t}} e where {W} and e.event = any(:metric_events) "
                         "and e.timestamp > now() - make_interval(hours => :hours) group by e.event", hours=hours)
    seen = {r["event"]: r for r in rows}
    dead = [m for m in ctx.metric_events if m not in seen]
    if dead:
        return CheckResult("metric_alive", "FAIL", f"no `{'`, `'.join(dead)}` events in the last {hours} h", "Is trackEvent wired and flushing (enable_events=True)? Event names are case-sensitive.",
                           {"dead": dead, "hours": hours})
    return CheckResult("metric_alive", "PASS", "; ".join(f"{m}: {seen[m]['n']} in {hours} h, last {seen[m]['last']:%H:%M:%S}Z" for m in ctx.metric_events))


@check("name_case")
async def name_case(ctx: ExperimentContext) -> CheckResult:
    rows = await _q(ctx, f"select e.event, count(*) as n from {{t}} e where {W} and e.event not like '$%' group by e.event")
    wanted = {m.lower(): m for m in ctx.metric_events}
    near = [(r["event"], r["n"]) for r in rows if r["event"].lower() in wanted and r["event"] != wanted[r["event"].lower()]]
    if near:
        return CheckResult("name_case", "FAIL", "; ".join(f"seen `{e}` ×{n}, metric expects `{wanted[e.lower()]}`" for e, n in near),
                           "Rename the event in the SDK call; Flagsmith matches names exactly and silently ignores the rest", {"near_misses": near})
    return CheckResult("name_case", "PASS", f"{len(rows)} distinct conversion name(s) in window, none a case-variant of the metric", evidence={"events": [r["event"] for r in rows]})


@check("orphans")
async def orphans(ctx: ExperimentContext, max_ratio: float = 0.05) -> CheckResult:
    rows = await _q(ctx, f"""
      with x as (select identifier, min(e.timestamp) as first from {{t}} e where {W} and e.event = '$flag_exposure' and e.feature_name = :feature group by identifier)
      select count(*) as total,
             count(*) filter (where x.identifier is null or m.identifier = '') as orphan,
             count(*) filter (where x.identifier is not null and m.timestamp < x.first) as pre_exposure
      from {{t}} m left join x on x.identifier = m.identifier
      where m.environment_key = :env_key and m.timestamp >= cast(:t0 as timestamptz) and m.timestamp < cast(:t1 as timestamptz) and m.event = any(:metric_events)""")
    r = rows[0]
    total, orphan, pre = int(r["total"] or 0), int(r["orphan"] or 0), int(r["pre_exposure"] or 0)
    lost = orphan + pre
    ratio = lost / total if total else 0
    ev = {"conversions": total, "orphan": orphan, "pre_exposure": pre, "ratio": round(ratio, 4)}
    if total and ratio > max_ratio:
        return CheckResult("orphans", "FAIL", f"{lost}/{total} conversions never matched an exposure ({orphan} unknown identity, {pre} before first exposure); Flagsmith drops them silently",
                           "Track conversions with the same identifier you evaluated, after the exposure", ev)
    return CheckResult("orphans", "PASS" if total else "WARN", f"{lost}/{total} conversions unmatched" if total else "no conversions in window yet", evidence=ev)


@check("dup_exposures")
async def dup_exposures(ctx: ExperimentContext, warn: float = 3.0, fail: float = 10.0) -> CheckResult:
    r = (await _q(ctx, f"select count(*) as rows, count(distinct (identifier, coalesce(value,''))) as pairs from {{t}} e where {W} and e.event = '$flag_exposure' and e.feature_name = :feature"))[0]
    rows_, pairs = int(r["rows"] or 0), int(r["pairs"] or 0)
    ratio = rows_ / pairs if pairs else 0
    ev = {"rows": rows_, "identity_variant_pairs": pairs, "ratio": round(ratio, 2)}
    if ratio > fail:
        return CheckResult("dup_exposures", "FAIL", f"{rows_} exposure rows for {pairs} identity/variant pairs ({ratio:.1f}×): clients re-send on every evaluation",
                           "Dedupe exposures client-side or run `steroid prune`; results are unaffected but the table grows unbounded (Flagsmith never deletes events)", ev)
    if ratio > warn:
        return CheckResult("dup_exposures", "WARN", f"{ratio:.1f}× duplicate exposures ({rows_} rows / {pairs} pairs)", "Consider deduping; harmless for results, costly for storage", ev)
    return CheckResult("dup_exposures", "PASS", f"{rows_} rows / {pairs} pairs = {ratio:.1f}×", evidence=ev)


@check("stuck_override")
async def stuck_override(ctx: ExperimentContext, hours: int = 24) -> CheckResult:
    """Flagsmith #9120: the rollout's segment override outlives the experiment (paused, or completed before 2.295) and shadows
    any edit to the environment default. Evidence = identity evaluations still landing on that override."""
    seg = f"experiment-{ctx.id}-rollout"
    r = await db.fetch_one(
        "select count(distinct identity) as n, max(received_at) as last from identity_event, jsonb_array_elements(flags) f "
        "where environment_id = :env and received_at > now() - make_interval(hours => :h) and :xid = any(in_experiments) "
        "and f->>'feature' = :feature and f->>'feature_segment' is not null", env=ctx.environment_id, h=hours, xid=ctx.id, feature=ctx.feature)
    n = int(r["n"] or 0) if r else 0
    edit = await db.fetch_one(
        "select changed_at, new_state->>'feature_state_value' as v from flag_change where feature_id = :f and environment_id = :env and event_type = 'FLAG_UPDATED' "
        "and new_state->>'feature_segment' is null and new_state->>'identity' is null and changed_at > cast(:t0 as timestamptz) order by changed_at desc limit 1",
        f=ctx.feature_id, env=ctx.environment_id, t0=ctx.started_at)
    ev = {"segment": seg, "identities_on_override_24h": n, "status": ctx.status, "default_edited_at": edit["changed_at"].isoformat() if edit else None}
    if ctx.status in ("paused", "completed") and n:
        return CheckResult("stuck_override", "FAIL", f"experiment is {ctx.status} but {n} identities in {hours} h still evaluate through the `{seg}` override; "
                           f"edits to the environment default reach none of them" + (f" (default set to `{edit['v']}` at {edit['changed_at']:%H:%M}Z)" if edit else ""),
                           "Delete the segment override, or complete the experiment with a rollout decision (2.295+). Flagsmith tracks this as #9120.", ev)
    if ctx.status == "running" and edit and n:
        return CheckResult("stuck_override", "WARN", f"environment default changed to `{edit['v']}` at {edit['changed_at']:%H:%M}Z while the experiment is running: "
                           f"{n} identities in the rollout ({ctx.rollout_percentage:.0f} %) never see it",
                           "Expected while the experiment runs; pause-and-edit is the trap. Change the rollout values instead.", ev)
    return CheckResult("stuck_override", "PASS", f"{ctx.status}; override `{seg}` is the intended path for {n} identities" if ctx.status == "running" else f"{ctx.status}; no identity evaluated through `{seg}` in {hours} h", evidence=ev)


@check("dead_config")
async def dead_config(ctx: ExperimentContext, days: int = 14) -> CheckResult:
    served = {r["v"] for r in await _q(ctx, f"select distinct coalesce(e.value,'') as v from {{t}} e where {W} and e.event = '$flag_exposure' and e.feature_name = :feature")}
    never = [k for k, share in ctx.split.items() if share > 0 and k not in served]
    segs = await db.fetch_all(
        "select s.name, coalesce(m.n, 0) as members from fs_segment s join fs_environment e on e.project_id = s.project_id "
        "left join (select seg->>'name' as name, count(distinct identity) as n from identity_event, jsonb_array_elements(segments) seg "
        "  where environment_id = :env and received_at > now() - make_interval(days => :d) and (seg->>'member')::bool group by 1) m on m.name = s.name "
        "where e.id = :env and s.name not like 'experiment-%' order by s.name", env=ctx.environment_id, d=days)
    dead_segs = [s["name"] for s in segs if not s["members"]]
    seen_any = (await db.fetch_one("select count(*) as n from identity_event where environment_id = :env and received_at > now() - make_interval(days => :d)", env=ctx.environment_id, d=days))["n"]
    ev = {"variants_never_served": never, "segments_matching_nobody": dead_segs, "served": sorted(served), "identity_evaluations_seen": seen_any}
    problems = []
    if never and served:
        problems.append(f"variant(s) {', '.join(f'`{v}` ({ctx.split[v]*100:.0f} %)' for v in never)} configured but never served")
    if dead_segs and seen_any:
        problems.append(f"segment(s) {', '.join(f'`{s}`' for s in dead_segs)} matched nobody in {days} d (overrides on them are dead)")
    if problems:
        return CheckResult("dead_config", "WARN", "; ".join(problems), "Check the segment rules and the rollout split; remove config that no identity can reach", ev)
    return CheckResult("dead_config", "PASS", f"every configured variant was served; {len(segs) - len(dead_segs)}/{len(segs)} segments matched someone" if served else "no exposures yet", evidence=ev)


@check("split_drift")
async def split_drift(ctx: ExperimentContext, warn_p: float = 0.01, fail_p: float = 0.001) -> CheckResult:
    """SRM against the rollout split. Flagsmith's own srm_p_value is null for experiment rollouts today (reads env-default allocations, TODO in results_query.py)."""
    res = await results_sql.results(ctx.env_key, ctx.feature, ctx.metric_events, ctx.started_at, ctx.ended_at, ctx.eng(), ctx.events_table)
    observed = {k: v["n"] for k, v in res["variants"].items()}
    total = sum(observed.values())
    ev = {"observed": observed, "expected_share": ctx.split, "excluded_identities": res["excluded_identities"], "flagsmith_srm": "pending for rollouts (null)"}
    if total < 100:
        return CheckResult("split_drift", "SKIP", f"{total} identities; SRM needs 100", evidence=ev)
    p = stats.srm_p_value(observed, ctx.split)
    if p is None:
        return CheckResult("split_drift", "SKIP", "split not computable from the rollout config", evidence=ev)
    ev["p_value"] = p
    exp_txt = "/".join(f"{int(round(s*100))}" for s in ctx.split.values())
    obs_txt = "/".join(str(observed.get(k, 0)) for k in ctx.split)
    if p < fail_p:
        return CheckResult("split_drift", "FAIL", f"observed {obs_txt} vs configured {exp_txt} → p={p:.2e}: sample-ratio mismatch; results are not trustworthy",
                           "Look for an unkeyed variant, a client caching one arm, or a segment that overlaps the rollout", ev)
    if p < warn_p:
        return CheckResult("split_drift", "WARN", f"observed {obs_txt} vs configured {exp_txt} → p={p:.3f}", "Watch it; investigate if it persists past 1,000 identities", ev)
    return CheckResult("split_drift", "PASS", f"observed {obs_txt} vs configured {exp_txt} → p={p:.2f} OK", evidence=ev)


ORDER = ["variant_key", "metric_alive", "name_case", "orphans", "dup_exposures", "stuck_override", "dead_config", "split_drift"]
_ = (CONTROL, timedelta)
