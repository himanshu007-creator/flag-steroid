"""Re-verify the Flagsmith behaviours flag-steroid depends on, against a live instance (demo stack by default).
Usage: uv run python scripts/verify_flagsmith.py [credentials.json] [api base]
Prints one line per fact. Nothing here is a test fixture; it is how the facts in docs were established."""
import json
import sys
import time

import httpx

creds = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "/data/credentials.json"))
base = (sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8000").rstrip("/") + "/api/v1"
c = httpx.Client(base_url=base, headers={"Authorization": f"Token {creds['token']}", "content-type": "application/json"}, timeout=30)
sdk = httpx.Client(base_url=base, headers={"X-Environment-Key": creds["server_key"]}, timeout=30)
P, E = creds["project_id"], creds["env_key"]


def fact(name, value):
    print(f"- {name}: {value}")


def evaluate(ident, traits=None):
    r = sdk.post("/identities/", json={"identifier": ident, "traits": [{"trait_key": k, "trait_value": v} for k, v in (traits or {}).items()]})
    r.raise_for_status()
    f = next(x for x in r.json()["flags"] if x["feature"]["name"] == "checkout_button")
    return {"value": f["feature_state_value"], "variant": f.get("variant"), "experiment": (f.get("metadata") or {}).get("experiment"), "enabled": f["enabled"]}


r = c.get("/processor/monitoring/")
fact("GET /processor/monitoring/ with user token", f"{r.status_code} {r.text[:120]}")

feats = {f["name"]: f for f in c.get(f"/projects/{P}/features/").json().get("results", [])}
if "checkout_button" not in feats:
    r = c.post(f"/projects/{P}/features/", json={"name": "checkout_button", "type": "MULTIVARIATE", "default_enabled": True, "initial_value": "control",
                                                 "multivariate_options": [{"type": "unicode", "string_value": "variant_a", "default_percentage_allocation": 50}]})
    r.raise_for_status()
    feats["checkout_button"] = r.json()
    c.post(f"/projects/{P}/features/", json={"name": "dark_mode", "default_enabled": False, "initial_value": "off"})
F = feats["checkout_button"]["id"]
mvo = c.get(f"/projects/{P}/features/{F}/mv-options/").json()
mvo = mvo.get("results", mvo)[0]
fact("MV option created via API has key", repr(mvo.get("key")))
r = c.patch(f"/projects/{P}/features/{F}/mv-options/{mvo['id']}/", json={"key": "variant_a"})
fact("PATCH mv-options/{id}/ {key} (fix for #8901)", f"{r.status_code} key={r.json().get('key') if r.status_code == 200 else r.text[:120]}")

mets = c.get(f"/environments/{E}/experiment-metrics/").json()
mets = mets.get("results", mets)
M = mets[0]["id"] if mets else c.post(f"/environments/{E}/experiment-metrics/", json={"name": "Purchases", "aggregation": "count", "direction": "up",
                                                                                      "definition": {"version": 1, "event": "purchase"}}).json()["id"]
exps = c.get(f"/environments/{E}/experiments/").json()
exps = exps.get("results", exps)
if not exps:
    r = c.post(f"/environments/{E}/experiments/", json={
        "feature": F, "name": "Checkout button test", "hypothesis": "variant_a lifts purchases",
        "metrics": [{"metric": str(M), "expected_direction": "increase"}],
        "experiment_rollout": {"enabled": True, "rollout_percentage": 100, "feature_state_value": {"type": "string", "value": "control"},
                               "multivariate_feature_state_values": [{"multivariate_feature_option": mvo["id"], "percentage_allocation": 50}]}})
    r.raise_for_status()
    exps = [r.json()]
X = exps[0]["id"]
if exps[0]["status"] == "created":
    r = c.post(f"/environments/{E}/experiments/{X}/start/")
    fact("start experiment", r.status_code)
time.sleep(1)
before = {i: evaluate(i, {"plan": "pro"}) for i in ("user-001", "user-002", "user-003", "user-004")}
fact("running: identity evaluations", before)

r = c.post(f"/environments/{E}/experiments/{X}/pause/")
fact("pause experiment", f"{r.status_code} status={r.json().get('status') if r.status_code < 300 else r.text[:100]}")
paused = {i: evaluate(i, {"plan": "pro"}) for i in before}
fact("paused: identity evaluations", paused)

fs = c.get(f"/environments/{E}/featurestates/", params={"feature": F}).json()
fs = [x for x in fs.get("results", fs) if x.get("feature_segment") is None and x.get("identity") is None]
r = c.patch(f"/environments/{E}/featurestates/{fs[0]['id']}/", json={"feature_state_value": {"type": "unicode", "string_value": "new_default"}})
fact("edit env default while paused override live", f"{r.status_code} value={r.json().get('feature_state_value') if r.status_code < 300 else r.text[:160]}")
time.sleep(1)
after = {i: evaluate(i, {"plan": "pro"}) for i in before}
fact("paused + default edited: identity evaluations (stuck override if still control/variant_a)", after)
fact("fresh identity after default edit", evaluate("user-fresh-999"))

r = c.post(f"/environments/{E}/experiments/{X}/complete/")
fact("complete without rollout decision", f"{r.status_code} {r.text[:160]}")
r = c.get(f"/environments/{E}/experiments/{X}/").json()
fact("experiment status now", r.get("status"))
