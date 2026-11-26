"""The deterministic why-ladder. A lookup, never inference:
  Flagsmith's own `reason` (2.295+) → identity override → segment override (feature_segment) → percentage split → environment default."""
from __future__ import annotations

RUNGS = {"identity_override": "identity override", "segment_override": "segment override", "split": "percentage split", "default": "environment default"}


def ladder(flag: dict, segments: list[dict] | None = None) -> dict:
    """flag = one entry of identity_event.flags (our compact shape). Returns {rung, label, reason, segment}."""
    reason = flag.get("reason")
    seg_name = None
    if reason and "segment=" in reason:
        seg_name = reason.split("segment=", 1)[1].split(";")[0].strip()
    if flag.get("identity") is not None or (reason or "").startswith("IDENTITY"):
        rung = "identity_override"
    elif flag.get("feature_segment") is not None or (reason or "").startswith("TARGETING_MATCH"):
        rung = "segment_override"
    elif flag.get("percentage_allocation") is not None or (reason or "").startswith("SPLIT"):
        rung = "split"
    else:
        rung = "default"
    if rung == "segment_override" and not seg_name and segments:
        members = [s["name"] for s in segments if s.get("member")]
        seg_name = members[0] if len(members) == 1 else None
    label = RUNGS[rung] + (f" `{seg_name}`" if seg_name else "")
    if rung == "split" and reason and "weight=" in reason:
        label += f" ({reason.split('weight=', 1)[1].split(';')[0]} %)"
    return {"rung": rung, "label": label, "reason": reason or f"derived: {RUNGS[rung]}", "segment": seg_name, "from_flagsmith": reason is not None}


async def card(env_id: int, identifier: str, feature: str, days: int = 14) -> dict | None:
    """The shareable why-card: latest evaluation + ladder, traits in play, value history with causes, config changes that touched the flag."""
    import json

    from .. import db
    from . import value_change

    ev = await db.fetch_one("select received_at, traits, segments, flags from identity_event where environment_id = :e and identity = :i order by received_at desc limit 1",
                            e=env_id, i=identifier)
    if not ev:
        return None
    flags = ev["flags"] if isinstance(ev["flags"], list) else json.loads(ev["flags"])
    segs = ev["segments"] if isinstance(ev["segments"], list) else json.loads(ev["segments"] or "[]")
    flag = next((f for f in flags if f.get("feature") == feature), None)
    if not flag:
        return None
    env = await db.fetch_one("select name, api_key from fs_environment where id = :e", e=env_id)
    changes = await db.fetch_all("select event_type, changed_by, changed_at, previous_state->>'feature_state_value' as old, new_state->>'feature_state_value' as new, "
                                 "new_state->'feature_segment'->'segment'->>'name' as segment from flag_change where environment_id = :e and feature = :f "
                                 "and changed_at > now() - make_interval(days => :d) order by changed_at desc limit 10", e=env_id, f=feature, d=days)
    hist = await value_change.timeline(env_id, identifier, feature)
    n_env = await db.fetch_one("select count(distinct identity) as n from identity_event where environment_id = :e and received_at > now() - make_interval(days => :d)", e=env_id, d=days)
    return {"identifier": identifier, "feature": feature, "environment": env["name"] if env else str(env_id), "env_key": env["api_key"] if env else None,
            "value": flag.get("value"), "enabled": flag.get("enabled"), "ladder": ladder(flag, segs), "evaluated_at": ev["received_at"],
            "traits": ev["traits"] if isinstance(ev["traits"], dict) else json.loads(ev["traits"] or "{}"),
            "segments": [s["name"] for s in segs if s.get("member")], "history": hist, "config_changes": changes,
            "observed_identities": n_env["n"] if n_env else 0, "days": days}


def card_text(c: dict) -> str:
    lines = [f"*{c['identifier']}* · `{c['feature']}` = *{c['value']}* ({'enabled' if c['enabled'] else 'disabled'}) in {c['environment']}",
             f"reason: {c['ladder']['label']} — {c['ladder']['reason']}" + ("" if c["ladder"]["from_flagsmith"] else " (derived)"),
             f"evaluated {c['evaluated_at']:%Y-%m-%d %H:%M:%S}Z · traits {c['traits'] or '{}'} · segments {', '.join(c['segments']) or 'none'}"]
    if c["history"]:
        lines.append(f"value history ({c['days']} d):")
        lines += [f"  {h['changed_at']:%m-%d %H:%M}Z  {h['old_value']} → {h['new_value']}  likely {h['cause']}: {h['evidence']}" for h in c["history"]]
    else:
        lines.append(f"no value change for this identity in {c['days']} d")
    if c["config_changes"]:
        lines.append("config changes on the flag:")
        lines += [f"  {x['changed_at']:%m-%d %H:%M}Z  {x['event_type']} {x['old']} → {x['new']}" + (f" (segment {x['segment']})" if x["segment"] else "") + f" by {x['changed_by']}" for x in c["config_changes"]]
    lines.append(f"source: flag-steroid identity webhook, {c['observed_identities']} observed remote-eval identities in {c['days']} d")
    return "\n".join(lines)
