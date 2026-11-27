"""Flagsmith segment-rule matcher over trait snapshots (same operators and ALL/ANY/NONE semantics as the Flagsmith engine,
minus PERCENTAGE_SPLIT which depends on hashing). Powers the what-if audience estimate and the segment-reach views."""
from __future__ import annotations

import re
from typing import Any

OPERATORS = ["EQUAL", "NOT_EQUAL", "CONTAINS", "NOT_CONTAINS", "GREATER_THAN", "GREATER_THAN_INCLUSIVE", "LESS_THAN", "LESS_THAN_INCLUSIVE", "REGEX", "IN", "IS_SET", "IS_NOT_SET", "MODULO"]


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def match_condition(cond: dict, traits: dict) -> bool:
    prop, op, val = cond.get("property"), cond.get("operator"), cond.get("value")
    present = prop in traits and traits[prop] is not None
    if op == "IS_SET":
        return present
    if op == "IS_NOT_SET":
        return not present
    if not present:
        return False
    t = traits[prop]
    ts, vs = str(t), "" if val is None else str(val)
    if op == "EQUAL":
        return ts.lower() == vs.lower() if isinstance(t, bool) or vs.lower() in ("true", "false") else (ts == vs or (_num(t) is not None and _num(t) == _num(vs)))
    if op == "NOT_EQUAL":
        return not match_condition({**cond, "operator": "EQUAL"}, traits)
    if op == "CONTAINS":
        return vs in ts
    if op == "NOT_CONTAINS":
        return vs not in ts
    if op == "REGEX":
        try:
            return re.search(vs, ts) is not None
        except re.error:
            return False
    if op == "IN":
        return ts in [x.strip() for x in vs.split(",")]
    if op == "MODULO":
        try:
            d, r = vs.split("|")
            return _num(t) is not None and _num(t) % float(d) == float(r)
        except ValueError:
            return False
    a, b = _num(t), _num(vs)
    if a is None or b is None:
        return False
    return {"GREATER_THAN": a > b, "GREATER_THAN_INCLUSIVE": a >= b, "LESS_THAN": a < b, "LESS_THAN_INCLUSIVE": a <= b}.get(op, False)


def match_rule(rule: dict, traits: dict) -> bool:
    kind = rule.get("type", "ALL")
    results = [match_condition(c, traits) for c in rule.get("conditions") or []] + [match_rule(r, traits) for r in rule.get("rules") or []]
    if kind == "ALL":
        return all(results) if results else True
    if kind == "ANY":
        return any(results)
    if kind == "NONE":
        return not any(results)
    return False


def match_segment(rules: list[dict], traits: dict) -> bool:
    """Flagsmith: a segment matches when every top-level rule matches."""
    return all(match_rule(r, traits) for r in rules) if rules else False


def simple_rules(conditions: list[dict]) -> list[dict]:
    """[{property, operator, value}] joined with ALL → Flagsmith rule shape."""
    return [{"type": "ALL", "rules": [{"type": "ANY", "conditions": [c]} for c in conditions], "conditions": []}]
