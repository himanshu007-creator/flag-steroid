"""Rule matcher follows Flagsmith's segment semantics on the demo segment shape."""
from flag_steroid.insights import rules as R

PRO = [{"id": 1, "type": "ALL", "rules": [{"id": 2, "type": "ANY", "conditions": [{"value": "pro", "operator": "EQUAL", "property": "plan"}]}], "conditions": []}]


def test_demo_segment_shape():
    assert R.match_segment(PRO, {"plan": "pro"})
    assert not R.match_segment(PRO, {"plan": "free"})
    assert not R.match_segment(PRO, {})
    assert not R.match_segment([], {"plan": "pro"})


def test_operators():
    t = {"plan": "pro", "age": "34", "country": "IN", "beta": "true"}
    c = lambda op, prop, val=None: R.match_condition({"operator": op, "property": prop, "value": val}, t)  # noqa: E731
    assert c("EQUAL", "age", "34.0") and c("GREATER_THAN", "age", "30") and not c("GREATER_THAN", "age", "40")
    assert c("LESS_THAN_INCLUSIVE", "age", "34") and c("CONTAINS", "country", "I") and c("NOT_CONTAINS", "country", "US")
    assert c("IN", "country", "US,IN,DE") and not c("IN", "country", "US,DE") and c("REGEX", "plan", "^p.*") and c("IS_SET", "beta") and c("IS_NOT_SET", "missing")
    assert c("EQUAL", "beta", "True") and c("MODULO", "age", "2|0") and not c("MODULO", "age", "3|0")
    assert R.match_segment(R.simple_rules([{"property": "plan", "operator": "EQUAL", "value": "pro"}, {"property": "country", "operator": "EQUAL", "value": "IN"}]), t)
    assert not R.match_segment(R.simple_rules([{"property": "plan", "operator": "EQUAL", "value": "pro"}, {"property": "country", "operator": "EQUAL", "value": "US"}]), t)
    assert R.match_rule({"type": "NONE", "conditions": [{"operator": "EQUAL", "property": "plan", "value": "free"}]}, t)
