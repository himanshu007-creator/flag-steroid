"""Segment and trait analytics: rule introspection and the readable rule summary.

The reach numbers themselves are exercised against the live stack; what is worth pinning here is the pure
logic that decides which traits a segment depends on, because that drives the blast-radius column on /traits.
"""
from flag_steroid.insights import segments as S

PRO = [{"id": 1, "type": "ALL", "rules": [{"id": 2, "type": "ANY", "conditions": [
    {"value": "pro", "operator": "EQUAL", "property": "plan"}]}], "conditions": []}]

NESTED = [{"type": "ALL", "rules": [
    {"type": "ANY", "conditions": [{"operator": "EQUAL", "property": "plan", "value": "pro"}]},
    {"type": "ALL", "rules": [{"type": "ANY", "conditions": [
        {"operator": "IN", "property": "country", "value": "DE,IN"},
        {"operator": "IS_SET", "property": "beta"}]}], "conditions": []},
]}]


def test_rule_properties_finds_every_trait_at_any_depth():
    assert S.rule_properties(PRO) == {"plan"}
    assert S.rule_properties(NESTED) == {"plan", "country", "beta"}


def test_rule_properties_tolerates_empty_and_malformed():
    assert S.rule_properties([]) == set()
    assert S.rule_properties(None) == set()
    assert S.rule_properties([{"type": "ALL"}]) == set()


def test_describe_reads_as_a_sentence():
    assert S.describe(PRO) == "plan is pro"
    out = S.describe(NESTED)
    assert "plan is pro" in out and "country is one of DE,IN" in out and "beta is set" in out


def test_describe_omits_the_value_for_presence_operators():
    rules = [{"type": "ALL", "rules": [{"type": "ANY", "conditions": [
        {"operator": "IS_NOT_SET", "property": "churned", "value": None}]}]}]
    assert S.describe(rules) == "churned is not set"


def test_describe_handles_no_conditions():
    assert S.describe([]) == "no conditions"


def test_overlap_is_symmetric_and_counts_the_diagonal_as_reach():
    segs = [
        {"name": "pro", "match": 3, "identities": ["a", "b", "c"]},
        {"name": "de", "match": 2, "identities": ["b", "d"]},
        {"name": "empty", "match": 0, "identities": []},
    ]
    o = S.overlap(segs)
    assert o["x"] == o["y"] == ["pro", "de"]  # a segment nobody matches is left out
    cell = {(x, y): n for x, y, n in o["data"]}
    assert cell[(0, 0)] == 3 and cell[(1, 1)] == 2  # diagonal is the segment's own reach
    assert cell[(0, 1)] == cell[(1, 0)] == 1  # b is in both
    assert o["max"] == 3
