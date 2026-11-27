"""Five incident-derived guards (research G: Knight 2012 → Cloudflare 2025 → Flagsmith Edge 2026). Each returns a GuardEvent or None.
Run on every flag change (surge, off-hours/unstaged, hot delete, shape change) and every 5 min (propagation lag)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .. import db
from ..insights.risk import off_hours


@dataclass(slots=True)
class GuardEvent:
    guard: str
    severity: str  # WARN | FAIL
    feature: str
    environment_id: int | None
    text: str
    change_id: int | None = None


def _pct(state: dict) -> float | None:
    """Rollout share implied by a feature state: 100 if enabled env default with no segment, else sum of MV allocations."""
    if not state:
        return None
    if not state.get("enabled"):
        return 0.0
    mv = state.get("multivariate_feature_state_values") or []
    return 100.0 if not mv else 100.0  # enabled → everyone evaluating it sees some value; MV shares split it


def _kind(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    s = str(v).strip()
    if s[:1] in "{[" and s[-1:] in "}]":
        return "json"
    if s.lstrip("-").replace(".", "", 1).isdigit():
        return "numeric-string"
    return "string"


async def on_change(change: dict) -> list[GuardEvent]:
    old, new = change.get("previous_state") or {}, change.get("new_state") or {}
    feature, env_id, at = change.get("feature"), change.get("environment_id"), change["changed_at"]
    if isinstance(at, str):
        at = datetime.fromisoformat(at.replace("Z", "+00:00"))
    env = await db.fetch_one("select name from fs_environment where id = :e", e=env_id) or {"name": "?"}
    out: list[GuardEvent] = []
    scope_default = not new.get("feature_segment") and not new.get("identity")
    # 1 Rollout Surge: env default flipped on, or MV split jumped ≥50 pp, with real traffic
    idents = (await db.fetch_one("select count(distinct identity) as n from identity_event where environment_id = :e and received_at > :t - interval '1 hour' and received_at <= :t", e=env_id, t=at))["n"]
    if scope_default and not old.get("enabled") and new.get("enabled") and idents >= 20:
        out.append(GuardEvent("rollout_surge", "WARN", feature, env_id,
                              f":rotating_light: *{feature}* in *{env['name']}* went off → on for everyone in one step by {change.get('changed_by')} at {at:%H:%M}Z. "
                              f"{idents} identities evaluated it in the last hour. No canary, no segment. Reply with /guard revert if unintended."))
    mv_old = {m.get("multivariate_feature_option", {}).get("id") if isinstance(m.get("multivariate_feature_option"), dict) else m.get("multivariate_feature_option"): float(m.get("percentage_allocation") or 0) for m in old.get("multivariate_feature_state_values") or []}
    mv_new = {m.get("multivariate_feature_option", {}).get("id") if isinstance(m.get("multivariate_feature_option"), dict) else m.get("multivariate_feature_option"): float(m.get("percentage_allocation") or 0) for m in new.get("multivariate_feature_state_values") or []}
    jump = max([abs(mv_new.get(k, 0) - mv_old.get(k, 0)) for k in set(mv_old) | set(mv_new)] or [0])
    if jump >= 50 and idents >= 20:
        out.append(GuardEvent("rollout_surge", "WARN", feature, env_id, f":rotating_light: *{feature}* in *{env['name']}*: a variant allocation moved {jump:.0f} pp in one step by {change.get('changed_by')}. {idents} identities/h are on this flag."))
    # 2 Off-hours / unstaged prod change
    is_prod = any(w in (env["name"] or "").lower() for w in ("prod", "production", "live"))
    if is_prod:
        staged = await db.fetch_one("select 1 from flag_change c join fs_environment e on e.id = c.environment_id where c.feature = :f and e.id <> :e and c.changed_at > :t - interval '24 hours' and c.changed_at <= :t limit 1", f=feature, e=env_id, t=at)
        if off_hours(at) or not staged:
            why = " and ".join([w for w, ok in (("off-hours", off_hours(at)), ("no staging change in the prior 24 h", not staged)) if ok])
            out.append(GuardEvent("offhours_unstaged", "WARN", feature, env_id, f":owl: Production change to *{feature}* by {change.get('changed_by')} at {at:%a %H:%M}Z: {why}. "
                                                                               f"{old.get('feature_state_value')!s} → {new.get('feature_state_value')!s}."))
    # 3 Hot-flag delete
    if change.get("event_type") == "FLAG_DELETED":
        hot = await db.fetch_one("select coalesce(sum(evaluations),0) as n, count(*) filter (where reason_kind <> 'default') as targeted from flag_eval_hourly where environment_id = :e and feature = :f and hour > now() - interval '7 days'", e=env_id, f=feature)
        if hot and hot["n"]:
            out.append(GuardEvent("hot_delete", "FAIL", feature, env_id, f":warning: *{feature}* was deleted by {change.get('changed_by')} but was evaluated {hot['n']} times in the last 7 d. Client code likely still references it; SDK fallbacks are now in effect."))
    # 4 Value shape change
    ko, kn = _kind(old.get("feature_state_value")), _kind(new.get("feature_state_value"))
    if old and ko != kn and not (ko == "null"):
        out.append(GuardEvent("shape_change", "WARN", feature, env_id, f":1234: *{feature}* value changed type {ko} → {kn} ({old.get('feature_state_value')!r} → {new.get('feature_state_value')!r}) by {change.get('changed_by')}. Typed SDKs may fail to parse."))
    return out


async def propagation_lag(minutes: int = 10, threshold: float = 0.2) -> list[GuardEvent]:
    """Env-default changes older than `minutes` where >20 % of evaluations since still return the old value (stale local-eval caches)."""
    rows = await db.fetch_all("""select c.id, c.feature, c.environment_id, c.changed_at, c.previous_state->>'feature_state_value' as old, c.new_state->>'feature_state_value' as new
        from flag_change c where c.event_type = 'FLAG_UPDATED' and c.new_state->>'feature_segment' is null and c.new_state->>'identity' is null
        and c.changed_at between now() - interval '2 hours' and now() - make_interval(mins => :m)
        and not exists (select 1 from guard_event g where g.change_id = c.id and g.guard = 'propagation_lag')""", m=minutes)
    out = []
    for c in rows:
        if c["old"] is None or c["old"] == c["new"]:
            continue
        r = await db.fetch_one("""select count(*) filter (where f->>'value' = :old and f->>'reason' like 'DEFAULT%') as stale, count(*) filter (where f->>'reason' like 'DEFAULT%') as total
            from identity_event, jsonb_array_elements(flags) f where environment_id = :e and f->>'feature' = :f and received_at > :t + make_interval(mins => :m)""",
                               old=c["old"], e=c["environment_id"], f=c["feature"], t=c["changed_at"], m=minutes)
        if r and r["total"] >= 20 and r["stale"] / r["total"] > threshold:
            out.append(GuardEvent("propagation_lag", "WARN", c["feature"], c["environment_id"],
                                  f":hourglass: *{c['feature']}* changed {minutes}+ min ago ({c['old']} → {c['new']}) but {100*r['stale']/r['total']:.0f} % of default evaluations still return the old value. Stale local-eval cache or stuck SDKs?", c["id"]))
    return out


async def record(events: list[GuardEvent], change_id: int | None = None) -> None:
    for e in events:
        await db.execute("insert into guard_event (at, guard, severity, feature, environment_id, change_id, text) values (now(), :g, :s, :f, :e, :c, :t)",
                         g=e.guard, s=e.severity, f=e.feature, e=e.environment_id, c=e.change_id or change_id, t=e.text)
