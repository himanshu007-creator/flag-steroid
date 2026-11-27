"""Segment and trait analytics computed locally from observed evaluations.

Flagsmith's UI shows a segment's rules. It never shows how many real identities match them, who those
identities are, which flags the segment actually decided, or how two segments overlap. All of that is
derivable from data flag-steroid already holds: `fs_segment.rules` from the config sync, the latest traits
per identity from `identity_event`, and the per-evaluation `segments` / `flags[].feature_segment` payload.
Nothing here calls the Flagsmith API.
"""
from __future__ import annotations

import json
import time
from typing import Any

from .. import db
from . import aggregates, rules


def _loads(v: Any) -> Any:
    return v if isinstance(v, (dict, list)) else json.loads(v or "null")


def rule_properties(node: Any, out: set[str] | None = None) -> set[str]:
    """Every trait name a segment's rule tree mentions, at any depth."""
    out = set() if out is None else out
    if isinstance(node, dict):
        if node.get("property"):
            out.add(str(node["property"]))
        for key in ("rules", "conditions"):
            rule_properties(node.get(key), out)
    elif isinstance(node, list):
        for n in node:
            rule_properties(n, out)
    return out


def describe(node: Any) -> str:
    """A segment's rules as one readable line, e.g. 'plan is pro AND country is one of DE, IN'."""
    ops = {"EQUAL": "is", "NOT_EQUAL": "is not", "CONTAINS": "contains", "NOT_CONTAINS": "does not contain",
           "GREATER_THAN": ">", "GREATER_THAN_INCLUSIVE": "≥", "LESS_THAN": "<", "LESS_THAN_INCLUSIVE": "≤",
           "REGEX": "matches", "IN": "is one of", "IS_SET": "is set", "IS_NOT_SET": "is not set", "MODULO": "modulo"}
    parts: list[str] = []

    def walk(n: Any) -> None:
        if isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            if n.get("property"):
                op = ops.get(n.get("operator", ""), n.get("operator", "?"))
                val = n.get("value")
                parts.append(f"{n['property']} {op}" + (f" {val}" if val not in (None, "") else ""))
            for key in ("rules", "conditions"):
                walk(n.get(key))

    walk(node)
    return " and ".join(parts) if parts else "no conditions"


async def _project_of(env_id: int) -> int:
    row = await db.fetch_one("select project_id from fs_environment where id = :e", e=env_id)
    return row["project_id"] if row else 0


_REACH: dict[tuple[int, int], tuple[float, dict]] = {}
_REACH_TTL = 12.0


async def reach(env_id: int, days: int = 14, fresh: bool = False) -> dict:
    """Cached briefly: replaying every segment's rules against every observed identity is pure Python over a
    trait snapshot, and the segments page, its drawer and the MCP tool all ask for the same answer."""
    key = (env_id, days)
    now = time.monotonic()
    hit = _REACH.get(key)
    if not fresh and hit and now - hit[0] < _REACH_TTL:
        return hit[1]
    out = await _reach(env_id, days)
    _REACH[key] = (now, out)
    return out


async def _reach(env_id: int, days: int = 14) -> dict:
    """Per segment: the rules, how many observed identities match them now, how many Flagsmith itself
    reported as members, and which flags the segment actually decided in the last 24 hours."""
    project = await _project_of(env_id)
    segs = await db.fetch_all("select id, name, rules from fs_segment where project_id = :p order by name", p=project)
    snap = await aggregates.trait_snapshot(env_id, days)

    # membership Flagsmith asserted, per evaluation, plus the flags each segment decided
    observed = await db.fetch_all(
        "select s->>'name' as name, count(distinct identity) as n from identity_event, "
        "lateral jsonb_array_elements(segments) s where environment_id = :e "
        "and received_at > now() - interval '24 hours' and (s->>'member')::bool group by 1", e=env_id)
    obs = {r["name"]: r["n"] for r in observed}

    # Flagsmith stores feature_segment as a bare id, but since 2.295 the reason string names the segment:
    # "TARGETING_MATCH; segment=pro_users". That is the only place the decision is attributed by name.
    decided = await db.fetch_all(
        "select substring(f->>'reason' from 'segment=(.*)$') as name, f->>'feature' as feature, f->>'value' as value, "
        "count(distinct identity) as n from identity_event, lateral jsonb_array_elements(flags) f "
        "where environment_id = :e and received_at > now() - interval '24 hours' "
        "and f->>'reason' like 'TARGETING_MATCH%' group by 1, 2, 3", e=env_id)
    by_seg: dict[str, list[dict]] = {}
    for r in decided:
        by_seg.setdefault(r["name"] or "", []).append({"feature": r["feature"], "value": r["value"], "n": r["n"]})

    changed = await db.fetch_all(
        "select related_object_id as id, max(created_at) as at from audit_event "
        "where related_object_type = 'SEGMENT' group by 1")
    last = {r["id"]: r["at"] for r in changed}

    out = []
    for s in segs:
        rule = _loads(s["rules"]) or []
        members = [i for i in snap if rules.match_segment(rule, i["traits"] or {})]
        out.append({
            "id": s["id"], "name": s["name"], "rules": rule, "summary": describe(rule),
            "traits": sorted(rule_properties(rule)),
            "match": len(members), "total": len(snap),
            "pct": round(100 * len(members) / len(snap)) if snap else 0,
            "identities": [m["identity"] for m in members],
            "observed": obs.get(s["name"], 0),
            "decides": sorted(by_seg.get(s["name"], []), key=lambda d: -d["n"]),
            "last_changed": last.get(s["id"]),
        })
    return {"segments": out, "total": len(snap), "days": days, "project": project}


def overlap(segments: list[dict], limit: int = 8) -> dict:
    """Pairwise identity overlap between the segments with the widest reach. Flagsmith shows this nowhere."""
    top = sorted((s for s in segments if s["match"]), key=lambda s: -s["match"])[:limit]
    names = [s["name"] for s in top]
    sets = [set(s["identities"]) for s in top]
    data, mx = [], 0
    for yi, ys in enumerate(sets):
        for xi, xs in enumerate(sets):
            n = len(ys) if xi == yi else len(ys & xs)
            mx = max(mx, n)
            data.append([xi, yi, n])
    return {"x": names, "y": names, "data": data, "max": mx}


async def trait_table(env_id: int, days: int = 14) -> list[dict]:
    """Every trait key with its reach, its top values, and which segments depend on it."""
    project = await _project_of(env_id)
    keys = await aggregates.trait_keys(env_id)
    segs = await db.fetch_all("select name, rules from fs_segment where project_id = :p", p=project)
    deps: dict[str, list[str]] = {}
    for s in segs:
        for prop in rule_properties(_loads(s["rules"]) or []):
            deps.setdefault(prop, []).append(s["name"])

    snap = await aggregates.trait_snapshot(env_id, days)
    out = []
    for k in keys:
        counts: dict[str, int] = {}
        for i in snap:
            v = (i["traits"] or {}).get(k["key"])
            if v is not None:
                counts[str(v)] = counts.get(str(v), 0) + 1
        top = sorted(counts.items(), key=lambda kv: -kv[1])
        out.append({**k, "values": top, "top": top[:6], "segments": sorted(deps.get(k["key"], []))})
    return out
