"""Pure mappers from Flagsmith webhook JSON to our rows. No I/O so they are trivially testable on recorded payloads."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

EXP_SEGMENT = re.compile(r"^experiment-(\d+)-rollout$")


def identity_row(body: bytes, received_at: datetime, seq: int) -> dict:
    d = json.loads(body)
    flags = d.get("flags") or []
    env_id = next((f["environment"] for f in flags if isinstance(f.get("environment"), int)), None)
    if env_id is None:
        env_id = d.get("environment") if isinstance(d.get("environment"), int) else 0
    segments = d.get("segments") or []
    return {
        "seq": seq,
        "received_at": received_at,
        "environment_id": env_id,
        "identity": str(d.get("identity") or d.get("identifier") or ""),
        "body_hash": hashlib.sha256(body).digest(),
        "received_minute": int(received_at.timestamp()) // 60,
        "traits": json.dumps({t["trait_key"]: t.get("trait_value") for t in d.get("traits") or [] if "trait_key" in t}),
        "segments": json.dumps([{"id": s.get("id"), "name": s.get("name"), "member": s.get("member")} for s in segments]),
        "flags": json.dumps([
            {
                "feature": (f.get("feature") or {}).get("name"),
                "feature_id": (f.get("feature") or {}).get("id"),
                "type": (f.get("feature") or {}).get("type"),
                "enabled": f.get("enabled"),
                "value": _s(f.get("feature_state_value")),
                "feature_segment": f.get("feature_segment"),
                "identity": f.get("identity"),
                "percentage_allocation": f.get("percentage_allocation"),
                **({"reason": f["reason"]} if "reason" in f else {}),
            }
            for f in flags
        ]),
        "in_experiments": [int(m.group(1)) for s in segments if s.get("member") and (m := EXP_SEGMENT.match(s.get("name") or ""))],
    }


def org_rows(body: bytes, received_at: datetime) -> tuple[str, dict | None]:
    """Returns ('audit', row) | ('flag_change', row) | ('other', None)."""
    d = json.loads(body)
    et, data = d.get("event_type"), d.get("data") or {}
    if et == "AUDIT_LOG_CREATED":
        return "audit", {
            "id": data["id"],
            "created_at": data.get("created_date"),
            "log": data.get("log"),
            "author_email": (data.get("author") or {}).get("email"),
            "author_id": (data.get("author") or {}).get("id"),
            "project_id": (data.get("project") or {}).get("id"),
            "environment_id": (data.get("environment") or {}).get("id"),
            "related_object_type": data.get("related_object_type"),
            "related_object_id": data.get("related_object_id"),
            "raw": json.dumps(data),
            "received_at": received_at,
        }
    if et in ("FLAG_UPDATED", "FLAG_DELETED"):
        state = data.get("new_state") or data.get("previous_state") or {}
        return "flag_change", {
            "event_type": et,
            "feature_id": (state.get("feature") or {}).get("id"),
            "feature": (state.get("feature") or {}).get("name"),
            "environment_id": (state.get("environment") or {}).get("id"),
            "changed_by": data.get("changed_by"),
            "changed_at": data.get("timestamp"),
            "previous_state": json.dumps(data.get("previous_state")),
            "new_state": json.dumps(data.get("new_state")),
            "received_at": received_at,
        }
    return "other", None


def _s(v: object) -> str | None:
    return None if v is None else str(v)
