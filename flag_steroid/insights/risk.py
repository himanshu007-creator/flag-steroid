"""Change risk score 0–100 for one flag change, from data we already hold. Nobody ships per-change risk (research C/G).
Inputs: traffic on the flag (evals/h), share of identities whose value flips within the hour, production-ness, off-hours,
dependents (flags whose rules name this one, best effort), and how long the flag had been untouched (stale-reuse pattern)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .. import db

PROD_WORDS = ("prod", "production", "live")


def off_hours(ts: datetime, tz_offset_h: float = 5.5) -> bool:
    local = ts.astimezone(UTC) + timedelta(hours=tz_offset_h)
    return local.weekday() >= 5 or not (9 <= local.hour < 19)


async def score(change: dict) -> dict:
    env_id, feature, at = change.get("environment_id"), change.get("feature"), change["changed_at"]
    if isinstance(at, str):
        at = datetime.fromisoformat(at.replace("Z", "+00:00"))
    env = await db.fetch_one("select name from fs_environment where id = :e", e=env_id) or {}
    evals = (await db.fetch_one("select coalesce(sum(evaluations),0) as n from flag_eval_hourly where environment_id = :e and feature = :f and hour > :t - interval '24 hours' and hour <= :t",
                                e=env_id, f=feature, t=at))["n"]
    idents = (await db.fetch_one("select count(distinct identity) as n from identity_event where environment_id = :e and received_at > :t - interval '24 hours' and received_at <= :t", e=env_id, t=at))["n"]
    prev = await db.fetch_one("select max(changed_at) as t from flag_change where environment_id = :e and feature = :f and changed_at < :t", e=env_id, f=feature, t=at)
    untouched_days = (at - prev["t"]).days if prev and prev["t"] else None
    deps = (await db.fetch_one("select count(*) as n from fs_segment where rules::text like :p", p=f'%"{feature}"%'))["n"]
    new, old = change.get("new_state") or {}, change.get("previous_state") or {}
    scope_default = not new.get("feature_segment") and not new.get("identity")
    enabled_flip = bool(old.get("enabled")) != bool(new.get("enabled"))
    parts = {
        "traffic": min(30, round(30 * min(1.0, (evals / 24) / 500))),            # 500 evals/h saturates
        "blast": 25 if scope_default and idents else (10 if new.get("feature_segment") else 3),
        "flip": 15 if enabled_flip else 5,
        "prod": 10 if any(w in (env.get("name") or "").lower() for w in PROD_WORDS) else 0,
        "off_hours": 10 if off_hours(at) else 0,
        "stale_reuse": 10 if untouched_days is not None and untouched_days >= 90 else 0,
        "dependents": min(10, 5 * int(deps)),
    }
    total = min(100, sum(parts.values()))
    band = "high" if total >= 60 else "medium" if total >= 35 else "low"
    why = []
    if parts["traffic"] >= 20:
        why.append(f"{int(evals/24)} evals/h")
    if parts["blast"] == 25:
        why.append(f"environment default · {idents} identities in 24 h")
    if enabled_flip:
        why.append("enabled flipped")
    if parts["prod"]:
        why.append("production")
    if parts["off_hours"]:
        why.append("off-hours")
    if parts["stale_reuse"]:
        why.append(f"untouched {untouched_days} d")
    if parts["dependents"]:
        why.append(f"{deps} segment rule(s) reference it")
    return {"score": total, "band": band, "parts": parts, "why": ", ".join(why) or "low traffic, scoped change"}
