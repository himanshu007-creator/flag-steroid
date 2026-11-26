"""identity_value_change (D29): one compact row per (env, identity, feature) value flip, with a cause.
Rebuilt per identity from its full identity_event history, so delivery order never matters (the webhook has no timestamp
and fires from a thread). ponytail: full rebuild per identity, incremental diff when an identity has >10k events."""
from __future__ import annotations

import json
from datetime import datetime

from .. import db

CAUSES = ("trait", "config", "override", "experiment", "unknown")


def _flags(ev: dict) -> dict[str, dict]:
    f = ev["flags"] if isinstance(ev["flags"], list) else json.loads(ev["flags"] or "[]")
    return {x["feature"]: x for x in f if x.get("feature")}


def _j(v):
    return v if isinstance(v, (dict, list)) or v is None else json.loads(v)


def classify(prev: dict, cur: dict, feature: str, config_changes: list[dict]) -> tuple[str, str | None, str]:
    """Returns (cause, cause_ref, evidence). config_changes = flag_change/audit rows for this feature in (prev.received_at, cur.received_at]."""
    pf, cf = _flags(prev).get(feature, {}), _flags(cur).get(feature, {})
    pt, ct = _j(prev["traits"]) or {}, _j(cur["traits"]) or {}
    changed_traits = sorted(k for k in set(pt) | set(ct) if pt.get(k) != ct.get(k))
    if cf.get("identity") is not None and pf.get("identity") is None:
        return "override", None, "identity override appeared"
    if pf.get("identity") is not None and cf.get("identity") is None:
        return "override", None, "identity override removed"
    pin, cin = set(prev["in_experiments"] or []), set(cur["in_experiments"] or [])
    if pin != cin and (cf.get("feature_segment") != pf.get("feature_segment")):
        return "experiment", ",".join(str(x) for x in sorted(cin ^ pin)), f"experiment membership changed {sorted(pin)} → {sorted(cin)}"
    if changed_traits and (pf.get("reason") != cf.get("reason") or pf.get("feature_segment") != cf.get("feature_segment") or not config_changes):
        return "trait", ",".join(changed_traits), "traits changed: " + ", ".join(f"{k}: {pt.get(k)!r} → {ct.get(k)!r}" for k in changed_traits)
    if config_changes:
        c = config_changes[0]
        return "config", str(c["ref"]), f"{c['kind']} #{c['ref']} at {c['at']:%H:%M:%S}Z: {c['what']}"
    return "unknown", None, "no trait, override, experiment or config change observed between the two evaluations"


async def rebuild(env_id: int, identity: str) -> int:
    events = await db.fetch_all("select received_at, traits, flags, in_experiments from identity_event where environment_id = :e and identity = :i order by received_at, id",
                                e=env_id, i=identity)
    if len(events) < 2:
        return 0
    span0, span1 = events[0]["received_at"], events[-1]["received_at"]
    cfg = await db.fetch_all(
        "select 'flag_change' as kind, id as ref, feature, changed_at as at, event_type || ' → ' || coalesce(new_state->>'feature_state_value','') as what "
        "from flag_change where environment_id = :e and changed_at > :t0 and changed_at <= :t1 "
        "union all select 'audit', id, null, created_at, log from audit_event where (environment_id = :e or environment_id is null) and created_at > :t0 and created_at <= :t1 "
        "and related_object_type in ('FEATURE_STATE','SEGMENT','FEATURE') order by at", e=env_id, t0=span0, t1=span1)
    rows = []
    for prev, cur in zip(events, events[1:], strict=False):
        pf, cf = _flags(prev), _flags(cur)
        for feature in sorted(set(pf) | set(cf)):
            old, new = (pf.get(feature) or {}).get("value"), (cf.get(feature) or {}).get("value")
            if old == new:
                continue
            window = [c for c in cfg if prev["received_at"] < c["at"] <= cur["received_at"] and (c["feature"] in (None, feature))]
            window = [c for c in window if c["kind"] == "flag_change" or feature in (c["what"] or "")] or window
            cause, ref, evidence = classify(prev, cur, feature, window)
            rows.append({"env_id": env_id, "identity": identity, "feature": feature, "old_value": old, "new_value": new, "cause": cause,
                         "cause_ref": ref, "changed_at": cur["received_at"], "evidence": evidence})
    async with db.engine().begin() as conn:
        from sqlalchemy import text
        await conn.execute(text("delete from identity_value_change where env_id = :e and identity = :i"), {"e": env_id, "i": identity})
        if rows:
            await conn.execute(text("insert into identity_value_change (env_id, identity, feature, old_value, new_value, cause, cause_ref, changed_at, evidence) "
                                    "values (:env_id, :identity, :feature, :old_value, :new_value, :cause, :cause_ref, :changed_at, :evidence)"), rows)
    return len(rows)


async def timeline(env_id: int, identity: str, feature: str | None = None, since: datetime | None = None) -> list[dict]:
    return await db.fetch_all("select feature, old_value, new_value, cause, cause_ref, changed_at, evidence from identity_value_change "
                              "where env_id = :e and identity = :i and (cast(:f as text) is null or feature = :f) and (cast(:s as timestamptz) is null or changed_at > :s) order by changed_at",
                              e=env_id, i=identity, f=feature, s=since)
