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
