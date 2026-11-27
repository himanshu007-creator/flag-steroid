"""Aggregate views for the dashboards. All SQL, all labelled "observed remote-eval identities".
reason_kind = first token of Flagsmith's reason (DEFAULT/STATIC → default, TARGETING_MATCH → segment, SPLIT → split, IDENTITY… → override)."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

from .. import db, stats

MIN_DEBT_DAYS = int(__import__("os").environ.get("STEROID_DEBT_MIN_DAYS", "7"))  # days of one-value evidence before REMOVE; the compose demo sets 0
PALETTE = ["var(--amber)", "var(--purple-soft)", "var(--info)", "var(--ok)", "var(--err)", "var(--teal)", "var(--pink)", "var(--muted)"]  # CSS tokens; charts.js resolves them per theme
KIND_SQL = ("case when f->>'identity' is not null or coalesce(f->>'reason','') like 'IDENTITY%' then 'override' "
            "when coalesce(f->>'reason','') like 'TARGETING_MATCH%' or (f->>'reason' is null and f->>'feature_segment' is not null) then 'segment' "
            "when coalesce(f->>'reason','') like 'SPLIT%' or (f->>'reason' is null and f->>'percentage_allocation' is not null) then 'split' else 'default' end")


def reason_kind(flag: dict) -> str:
    r = flag.get("reason") or ""
    if flag.get("identity") is not None or r.startswith("IDENTITY"):
        return "override"
    if r.startswith("TARGETING_MATCH") or (not r and flag.get("feature_segment") is not None):
        return "segment"
    if r.startswith("SPLIT") or (not r and flag.get("percentage_allocation") is not None):
        return "split"
    return "default"


async def rollup(rows: list[dict]) -> None:
    """Called by the writer with parsed identity rows: bump flag_eval_hourly."""
    agg: dict[tuple, int] = {}
    for r in rows:
        hour = r["received_at"].replace(minute=0, second=0, microsecond=0)
        for f in json.loads(r["flags"]) if isinstance(r["flags"], str) else r["flags"]:
            k = (r["environment_id"], f.get("feature"), f.get("value"), reason_kind(f), hour)
            agg[k] = agg.get(k, 0) + 1
    if agg:
        await db.execute("insert into flag_eval_hourly (environment_id, feature, value, reason_kind, hour, evaluations) values (:e, :f, :v, :k, :h, :n) "
                         "on conflict (environment_id, feature, value, reason_kind, hour) do update set evaluations = flag_eval_hourly.evaluations + excluded.evaluations",
                         rows=[{"e": e, "f": f, "v": v, "k": k, "h": h, "n": n} for (e, f, v, k, h), n in agg.items()])


async def backfill_if_empty() -> int:
    if (await db.fetch_one("select count(*) as n from flag_eval_hourly"))["n"]:
        return 0
    await db.execute(f"""insert into flag_eval_hourly (environment_id, feature, value, reason_kind, hour, evaluations)
      select environment_id, f->>'feature', f->>'value', {KIND_SQL}, date_trunc('hour', received_at), count(*)
      from identity_event, jsonb_array_elements(flags) f where f->>'feature' is not null group by 1,2,3,4,5 on conflict do nothing""")
    return (await db.fetch_one("select count(*) as n from flag_eval_hourly"))["n"]


def _palette(values: list[str]) -> dict[str, str]:
    return {v: PALETTE[i % len(PALETTE)] for i, v in enumerate(values)}


_CARDS: dict[tuple[int, int], tuple[float, list[dict]]] = {}
_CARDS_TTL = 12.0


async def flag_cards(env_id: int, hours: int = 24, fresh: bool = False) -> list[dict]:
    """Cached briefly. The widest query expands every evaluation in the window to find each identity's latest
    value per flag, which is the single biggest cost in the UI; the overview, the flags page and the MCP
    list_flags tool all want the same answer, and the underlying rollup only moves hourly."""
    key = (env_id, hours)
    now = time.monotonic()
    hit = _CARDS.get(key)
    if not fresh and hit and now - hit[0] < _CARDS_TTL:
        return hit[1]
    cards = await _flag_cards(env_id, hours)
    _CARDS[key] = (now, cards)
    return cards


async def _flag_cards(env_id: int, hours: int = 24) -> list[dict]:
    # eight independent reads: issue them together, because the widest one scans every evaluation in the window
    feats, latest, hourly, totals, flips, changes, last_eval, one_value = await asyncio.gather(
        db.fetch_all("select f.id, f.name, f.type, f.created_at from fs_feature f join fs_environment e on e.project_id = f.project_id where e.id = :e order by f.name", e=env_id),
        db.fetch_all(f"""with last as (
        select distinct on (identity, f->>'feature') identity, f->>'feature' as feature, f->>'value' as value, {KIND_SQL} as kind
        from identity_event, jsonb_array_elements(flags) f where environment_id = :e and received_at > now() - make_interval(hours => :h)
        order by identity, f->>'feature', received_at desc)
      select feature, value, kind, count(*) as identities from last group by 1,2,3""", e=env_id, h=hours),
        db.fetch_all("select feature, hour, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and hour > now() - make_interval(hours => :h) group by 1,2 order by 2", e=env_id, h=hours),
        db.fetch_all("select feature, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and hour > now() - make_interval(hours => :h) group by 1", e=env_id, h=hours),
        db.fetch_all("select feature, count(*) as n from identity_value_change where env_id = :e and changed_at > now() - make_interval(hours => :h) group by 1", e=env_id, h=hours),
        db.fetch_all("select distinct on (feature) feature, changed_at, changed_by, new_state->>'feature_state_value' as new from flag_change where environment_id = :e order by feature, changed_at desc", e=env_id),
        db.fetch_all("select feature, max(hour) as last, min(hour) as first from flag_eval_hourly where environment_id = :e group by 1", e=env_id),
        db.fetch_all("select feature, count(distinct value) as nv from flag_eval_hourly where environment_id = :e and hour > now() - interval '30 days' group by 1", e=env_id),
    )
    by = lambda rows, key="feature": {r[key]: r for r in rows}  # noqa: E731
    T, F, C, L, NV = by(totals), by(flips), by(changes), by(last_eval), by(one_value)
    now = datetime.now(UTC)
    cards = []
    for ft in feats:
        name = ft["name"]
        rows = [r for r in latest if r["feature"] == name]
        share: dict[str, int] = {}
        kinds: dict[str, int] = {}
        for r in rows:
            share[r["value"]] = share.get(r["value"], 0) + r["identities"]
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + r["identities"]
        ident_total = sum(share.values())
        series = [int(r["n"]) for r in hourly if r["feature"] == name]
        evals = int(T.get(name, {}).get("n") or 0)
        le = L.get(name)
        age_days = (now - (ft["created_at"] or now)).days if ft["created_at"] else 999
        if not le or (now - le["last"]) > timedelta(days=7):
            status = "inactive" if le or age_days > 7 else "new"
        elif age_days <= 7:
            status = "new"
        elif NV.get(name, {}).get("nv", 0) == 1 and (now - le["first"]) >= timedelta(days=30) and not C.get(name):
            status = "launched"
        else:
            status = "active"
        values = sorted(share, key=lambda v: -share[v])
        cards.append({"name": name, "type": ft["type"], "evals": evals, "identities": ident_total, "share": [(v, share[v], round(100 * share[v] / ident_total) if ident_total else 0) for v in values],
                      "colors": _palette(values), "kinds": kinds, "flips": int(F.get(name, {}).get("n") or 0), "last_change": C.get(name), "status": status,
                      "spark": series, "load_bearing": evals > 0 and len(values) > 1})
    return cards


async def flag_detail(env_id: int, feature: str, hours: int = 48) -> dict:
    hourly = await db.fetch_all("select hour, value, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and feature = :f and hour > now() - make_interval(hours => :h) group by 1,2 order by 1",
                                e=env_id, f=feature, h=hours)
    kinds = await db.fetch_all("select hour, reason_kind, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and feature = :f and hour > now() - make_interval(hours => :h) group by 1,2 order by 1",
                               e=env_id, f=feature, h=hours)
    hours_axis = sorted({r["hour"] for r in hourly} | {r["hour"] for r in kinds})
    values = sorted({r["value"] for r in hourly}, key=lambda v: -sum(int(r["n"]) for r in hourly if r["value"] == v))
    series = {v: [0] * len(hours_axis) for v in values}
    idx = {h: i for i, h in enumerate(hours_axis)}
    for r in hourly:
        series[r["value"]][idx[r["hour"]]] = int(r["n"])
    kind_names = ["default", "segment", "split", "override"]
    kind_series = {k: [0] * len(hours_axis) for k in kind_names}
    for r in kinds:
        kind_series[r["reason_kind"]][idx[r["hour"]]] = int(r["n"])
    changes = await db.fetch_all("select id, event_type, changed_at, changed_by, previous_state->>'feature_state_value' as old, new_state->>'feature_state_value' as new, "
                                 "coalesce(new_state->'feature_segment'->'segment'->>'name', previous_state->'feature_segment'->'segment'->>'name') as segment "
                                 "from flag_change where environment_id = :e and feature = :f and changed_at > now() - make_interval(hours => :h) order by changed_at", e=env_id, f=feature, h=hours)
    for c in changes:
        c["moved"] = (await db.fetch_one("select count(distinct identity) as n from identity_value_change where env_id = :e and feature = :f and cause = 'config' and changed_at > :t and changed_at <= :t + interval '1 hour'",
                                         e=env_id, f=feature, t=c["changed_at"]))["n"]
        win = ("select f->>'value' as value, count(*) as n from identity_event, jsonb_array_elements(flags) f where environment_id = :e and f->>'feature' = :f "
               "and received_at >= :a and received_at < :b group by 1")
        before = await db.fetch_all(win, e=env_id, f=feature, a=c["changed_at"] - timedelta(hours=1), b=c["changed_at"])
        after = await db.fetch_all(win, e=env_id, f=feature, a=c["changed_at"], b=c["changed_at"] + timedelta(hours=1))
        c["mix_before"], c["mix_after"] = _mix(before), _mix(after)
    heat = await db.fetch_all("""select seg->>'name' as segment, f->>'value' as value, count(distinct identity) as n
        from identity_event, jsonb_array_elements(flags) f, jsonb_array_elements(segments) seg
        where environment_id = :e and f->>'feature' = :f and (seg->>'member')::bool and received_at > now() - interval '24 hours' group by 1,2 order by 1,2""", e=env_id, f=feature)
    audience = await db.fetch_all(f"""select distinct on (identity) identity, f->>'value' as value, f->>'reason' as reason, {KIND_SQL} as kind, received_at, traits, segments
        from identity_event, jsonb_array_elements(flags) f where environment_id = :e and f->>'feature' = :f and received_at > now() - interval '24 hours'
        order by identity, received_at desc""", e=env_id, f=feature)
    audience.sort(key=lambda r: r["received_at"], reverse=True)
    split_obs = await db.fetch_all("select value, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and feature = :f and reason_kind = 'split' and hour > now() - interval '7 days' group by 1", e=env_id, f=feature)
    mv = await db.fetch_all("select o.key, o.string_value, o.integer_value, o.boolean_value, o.default_percentage_allocation from fs_mv_option o join fs_feature f on f.id = o.feature_id join fs_environment e on e.project_id = f.project_id where e.id = :e and f.name = :f", e=env_id, f=feature)
    integrity = _integrity(split_obs, mv)
    unknown_flips = (await db.fetch_one("select count(*) as n from identity_value_change where env_id = :e and feature = :f and cause = 'unknown' and changed_at > now() - interval '7 days'", e=env_id, f=feature))["n"]
    return {"feature": feature, "hours": hours_axis, "vals": values, "series": series, "colors": _palette(values), "kind_series": kind_series, "changes": changes,
            "heat": heat, "heat_max": max([int(r["n"]) for r in heat] or [1]), "segments": sorted({r["segment"] for r in heat}), "audience": audience,
            "integrity": integrity, "unknown_flips": unknown_flips, "total": sum(sum(s) for s in series.values())}


def _mix(rows: list[dict]) -> list[tuple[str, int]]:
    tot = sum(int(r["n"]) for r in rows) or 1
    return sorted(((r["value"], round(100 * int(r["n"]) / tot)) for r in rows), key=lambda x: -x[1])


def _integrity(observed: list[dict], mv: list[dict]) -> dict | None:
    if not mv:
        return None
    conf = {}
    for o in mv:
        v = o["key"] or (o["string_value"] if o["string_value"] is not None else str(o["integer_value"] if o["integer_value"] is not None else o["boolean_value"]))
        conf[v] = float(o["default_percentage_allocation"] or 0)
    obs = {r["value"]: int(r["n"]) for r in observed}
    total = sum(obs.values())
    exp_share = {k: v / 100 for k, v in conf.items() if v > 0}
    rows = [{"value": v, "configured": conf.get(v), "observed": round(100 * obs.get(v, 0) / total, 1) if total else None} for v in sorted(set(conf) | set(obs))]
    p = stats.srm_p_value({k: obs.get(k, 0) for k in exp_share}, exp_share) if total >= 100 and len(exp_share) >= 2 else None
    return {"rows": rows, "total": total, "p": p, "note": "configured = environment-default allocation; split reasons only"}


async def changes_feed(limit: int = 50) -> list[dict]:
    return await db.fetch_all("select c.*, e.name as env, e.api_key from flag_change c left join fs_environment e on e.id = c.environment_id order by changed_at desc limit :l", l=limit)


async def experiment_series(ctx) -> dict:
    """Cumulative distinct identities per variant per hour + conversion rate per arm with a 95 % Wald interval and relative lift vs control."""
    from ..checks import results_sql

    rows = await db.fetch_all(f"""with first as (
        select identifier, coalesce(value,'') as variant, min(timestamp) as t from {ctx.events_table} e
        where environment_key = :k and event = '$flag_exposure' and feature_name = :f and timestamp >= cast(:t0 as timestamptz) and timestamp < cast(:t1 as timestamptz)
        group by identifier, variant)
      select date_trunc('hour', t) as hour, variant, count(*) as n from first group by 1,2 order by 1""", ctx.eng(), k=ctx.env_key, f=ctx.feature, t0=ctx.started_at, t1=ctx.window_end)
    hs = sorted({r["hour"] for r in rows})
    hours = []
    if hs:  # every hour from the first exposure to now, so the cumulative curve carries forward
        h, end = hs[0], datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        while h <= end:
            hours.append(h)
            h += timedelta(hours=1)
    variants = sorted({r["variant"] for r in rows}, key=lambda v: (v != "control", v))
    cum = {v: [] for v in variants}
    run = dict.fromkeys(variants, 0)
    idx = {(r["hour"], r["variant"]): int(r["n"]) for r in rows}
    for h in hours:
        for v in variants:
            run[v] += idx.get((h, v), 0)
            cum[v].append(run[v])
    res = await results_sql.results(ctx.env_key, ctx.feature, ctx.metric_events, ctx.started_at, ctx.ended_at, ctx.eng(), ctx.events_table)
    arms = []
    ctrl = res["variants"].get("control")
    pc = (ctrl.get("converters", 0) / ctrl["n"]) if ctrl and ctrl["n"] else None
    for v in variants:
        a = res["variants"].get(v)
        if not a or not a["n"]:
            arms.append({"name": v, "n": 0, "conv": 0, "events": 0, "rate": None})
            continue
        n, c = a["n"], a.get("converters", 0)  # converting identities, not conversion events (count metric sums events)
        p = c / n
        se = (p * (1 - p) / n) ** 0.5 if 0 < p < 1 else (1 / n) ** 0.5
        lift = (p - pc) / pc if pc else None
        lo, hi = max(0.0, p - 1.96 * se), min(1.0, p + 1.96 * se)
        sig = None
        if pc and ctrl and v != "control":
            se_d = (p * (1 - p) / n + pc * (1 - pc) / ctrl["n"]) ** 0.5 if 0 < p < 1 and 0 < pc < 1 else None
            if se_d:
                z = (p - pc) / se_d
                sig = "up" if z > 1.96 else "down" if z < -1.96 else "flat"
        arms.append({"name": v, "n": n, "conv": c, "events": a["sum"], "rate": p, "lo": lo, "hi": hi, "lift": lift, "sig": sig})
    palette = _palette(variants)
    return {"x": [int(h.timestamp()) for h in hours], "series": [{"label": v, "color": palette[v], "data": cum[v]} for v in variants], "stacked": False,
            "arms": arms, "colors": palette, "max_rate": max([a["hi"] for a in arms if a.get("rate") is not None] or [0.05])}


async def trait_snapshot(env_id: int, days: int = 14) -> list[dict]:
    """Latest traits per identity (observed remote-eval identities only)."""
    return await db.fetch_all("select distinct on (identity) identity, traits, received_at from identity_event where environment_id = :e and received_at > now() - make_interval(days => :d) "
                              "order by identity, received_at desc", e=env_id, d=days)


async def trait_keys(env_id: int) -> list[dict]:
    return await db.fetch_all("select k as key, count(distinct identity) as identities, count(distinct t.value) as distinct_values, (array_agg(distinct t.value))[1:5] as sample "
                              "from identity_event, jsonb_each_text(traits) t(k, value) where environment_id = :e and received_at > now() - interval '14 days' group by k order by 2 desc", e=env_id)


async def whatif(env_id: int, conditions: list[dict], current_segment_id: int | None = None) -> dict:
    """Replay proposed conditions against the latest trait snapshot. If current_segment_id is given, compare to that segment's rules."""
    import json as _json

    from . import rules as R

    snap = await trait_snapshot(env_id)
    proposed = R.simple_rules(conditions)
    now_rules = None
    if current_segment_id:
        seg = await db.fetch_one("select rules from fs_segment where id = :s", s=current_segment_id)
        if seg:
            now_rules = seg["rules"] if isinstance(seg["rules"], list) else _json.loads(seg["rules"] or "[]")
    hits, now_hits, gained, lost = [], 0, [], []
    for r in snap:
        traits = r["traits"] if isinstance(r["traits"], dict) else _json.loads(r["traits"] or "{}")
        p = R.match_segment(proposed, traits)
        c = R.match_segment(now_rules, traits) if now_rules is not None else False
        if p:
            hits.append({"identity": r["identity"], "traits": traits})
        now_hits += c
        if p and not c:
            gained.append({"identity": r["identity"], "traits": traits})
        if c and not p:
            lost.append({"identity": r["identity"], "traits": traits})
    return {"total": len(snap), "matches": len(hits), "sample": hits[:12], "now": now_hits if now_rules is not None else None,
            "gained": len(gained), "lost": len(lost), "gained_sample": gained[:12], "lost_sample": lost[:12]}


async def debt(env_id: int, days: int = 30) -> list[dict]:
    """Evidence-based flag debt: what each flag actually served, not when it was last edited."""
    feats = await db.fetch_all("select f.id, f.name, f.created_at from fs_feature f join fs_environment e on e.project_id = f.project_id where e.id = :e order by f.name", e=env_id)
    served = await db.fetch_all("select feature, value, sum(evaluations) as n, min(hour) as first, max(hour) as last from flag_eval_hourly where environment_id = :e and hour > now() - make_interval(days => :d) group by 1,2", e=env_id, d=days)
    daily = await db.fetch_all("select feature, date_trunc('day', hour) as day, count(distinct value) as nv, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and hour > now() - make_interval(days => :d) group by 1,2 order by 2", e=env_id, d=days)
    changes = await db.fetch_all("select feature, max(changed_at) as last, count(*) as n from flag_change where environment_id = :e and changed_at > now() - make_interval(days => :d) "
                                 "and previous_state->>'enabled' is not null group by 1", e=env_id, d=days)  # creation emits a FLAG_UPDATED with an empty previous state; not a change
    live_exp = {r["name"] for r in await db.fetch_all("select f.name from fs_experiment x join fs_feature f on f.id = x.feature_id where x.environment_id = :e and x.status in ('running','paused')", e=env_id)}
    overrides = await db.fetch_all("select feature, sum(evaluations) as n from flag_eval_hourly where environment_id = :e and reason_kind = 'override' and hour > now() - make_interval(days => :d) group by 1", e=env_id, d=days)
    now = datetime.now(UTC)
    ch = {r["feature"]: r for r in changes}
    ov = {r["feature"]: int(r["n"]) for r in overrides}
    out = []
    for f in feats:
        rows = [r for r in served if r["feature"] == f["name"]]
        total = sum(int(r["n"]) for r in rows)
        values = sorted(rows, key=lambda r: -int(r["n"]))
        first = min((r["first"] for r in rows), default=None)
        last = max((r["last"] for r in rows), default=None)
        data_days = (now - first).days if first else 0
        spark = [int(r["n"]) for r in daily if r["feature"] == f["name"]]
        nv = len(values)
        if not rows or (last and (now - last).days >= 7):
            verdict, why = "INACTIVE", f"no evaluations in {days} d" if not rows else f"last evaluation {(now - last).days} d ago"
        elif nv == 1 and data_days >= MIN_DEBT_DAYS and f["name"] not in ch and f["name"] not in live_exp:
            verdict, why = "REMOVE", f"served `{values[0]['value']}` to 100 % of {total} evaluations for {data_days} d, no change, no experiment"
        elif nv == 1:
            verdict, why = "PERMANENT?", f"one value for {data_days} d" + (f", changed {ch[f['name']]['n']}× recently" if f["name"] in ch else "") + (", in an experiment" if f["name"] in live_exp else "")
        else:
            verdict, why = "ACTIVE", f"{nv} values served; top `{values[0]['value']}` {round(100 * int(values[0]['n']) / total)} %"
        out.append({"id": f["id"], "name": f["name"], "verdict": verdict, "why": why, "evals": total, "served": [(r["value"], int(r["n"])) for r in values[:4]],
                    "data_days": data_days, "last_change": ch.get(f["name"], {}).get("last"), "spark": spark, "override_evals": ov.get(f["name"], 0),
                    "age_days": (now - f["created_at"]).days if f["created_at"] else None,
                    "fix": {"REMOVE": f"hardcode `{values[0]['value'] if values else ''}` and delete the flag", "INACTIVE": "nothing evaluates it: archive", "PERMANENT?": "decide: permanent config or remove", "ACTIVE": ""}[verdict]})
    order = {"REMOVE": 0, "INACTIVE": 1, "PERMANENT?": 2, "ACTIVE": 3}
    return sorted(out, key=lambda r: (order[r["verdict"]], -r["evals"]))


async def drift(project_id: int) -> dict:
    envs = await db.fetch_all("select id, name, api_key from fs_environment where project_id = :p order by id", p=project_id)
    states = await db.fetch_all("select s.*, f.name as feature from fs_feature_state s join fs_feature f on f.id = s.feature_id where f.project_id = :p", p=project_id)
    feats = sorted({s["feature"] for s in states})
    by = {(s["environment_id"], s["feature"]): s for s in states}
    rows = []
    for f in feats:
        cells = []
        for e in envs:
            s = by.get((e["id"], f))
            cells.append({"env": e["name"], "state": s})
        sig = {(c["state"]["enabled"], str(c["state"]["value"]), c["state"]["segment_overrides"]) if c["state"] else None for c in cells}
        last = await db.fetch_one("select max(changed_at) as t, (array_agg(changed_by order by changed_at desc))[1] as who from flag_change where feature = :f", f=f)
        rows.append({"feature": f, "cells": cells, "drifted": len(sig) > 1, "since": last["t"] if last else None, "who": last["who"] if last else None})
    return {"envs": envs, "rows": rows, "drifted": sum(r["drifted"] for r in rows)}
