"""Ingest contract: HMAC on raw bytes, pure parsers on recorded payloads, never-5xx even on garbage."""
import hashlib
import hmac
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from flag_steroid.ingest import parse, verify, writer
from flag_steroid.ingest.webhooks import router

FX = Path(__file__).parent / "fixtures" / "2.290.0"
NOW = datetime.now(UTC)


def test_signature_on_raw_bytes():
    body = b'{"b":1,"a":2}'
    sig = hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert verify.signature_ok("s", body, sig) is True
    assert verify.signature_ok("s", json.dumps(json.loads(body), sort_keys=True).encode(), sig) is False  # re-serialised → different bytes
    assert verify.signature_ok("", body, None) is None


def test_identity_row_from_recorded_payload():
    row = parse.identity_row((FX / "identity.json").read_bytes(), NOW, 7)
    assert row["identity"] == "ana-0" and row["environment_id"] == 1 and row["seq"] == 7
    flags = json.loads(row["flags"])
    cb = next(f for f in flags if f["feature"] == "checkout_button")
    assert cb["value"] == "variant_a" and cb["feature_segment"] == 1 and cb["identity"] is None
    assert row["in_experiments"] == [1]
    assert json.loads(row["segments"])[1] == {"id": 2, "name": "pro_users", "member": False}


def test_audit_and_flag_change_rows():
    kind, row = parse.org_rows((FX / "audit.json").read_bytes(), NOW)
    assert kind == "audit" and row["id"] == 39 and row["environment_id"] == 1 and "checkout_button" in row["log"]
    kind, row = parse.org_rows((FX / "flag_updated.json").read_bytes(), NOW)
    assert kind == "flag_change" and row["event_type"] == "FLAG_UPDATED" and row["feature"] == "checkout_button"
    assert json.loads(row["new_state"])["multivariate_feature_state_values"][0]["percentage_allocation"] == 70.0
    assert parse.org_rows(b'{"event_type":"SOMETHING_NEW"}', NOW) == ("other", None)


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI

    monkeypatch.setenv("STEROID_WEBHOOK_SECRET", "sek")
    from flag_steroid import config

    config.settings.cache_clear()
    app = FastAPI()
    app.include_router(router)
    writer.queue = __import__("asyncio").Queue(maxsize=10)
    return TestClient(app)


def test_never_5xx(client):
    sig = lambda b: hmac.new(b"sek", b, hashlib.sha256).hexdigest()
    good = (FX / "identity.json").read_bytes()
    assert client.post("/ingest/identity", content=good, headers={"x-flagsmith-signature": sig(good)}).status_code == 202
    assert client.post("/ingest/identity", content=good, headers={"x-flagsmith-signature": "nope"}).status_code == 401
    garbage = b"\xff\x00not json"
    r = client.post("/ingest/flagsmith", content=garbage, headers={"x-flagsmith-signature": sig(garbage)})
    assert r.status_code == 202  # accepted; the raw row carries the parse error
    assert client.post("/ingest/identity", content=b"", headers={"x-flagsmith-signature": sig(b"")}).status_code == 202
    assert writer.queue.qsize() == 4  # all four persisted, including the bad-signature one


FX2 = Path(__file__).parent / "fixtures" / "2.295.2"


def test_2295_identity_payload_carries_reason():
    """Flagsmith 2.295.2 adds `reason` per flag (verified 26 Nov 2026). We keep it verbatim; the why-ladder prefers it."""
    row = parse.identity_row((FX2 / "identity.json").read_bytes(), NOW, 1)
    flags = {f["feature"]: f for f in json.loads(row["flags"])}
    assert flags["checkout_button"]["reason"] == "TARGETING_MATCH; segment=experiment-1-rollout"
    assert flags["dark_mode"]["reason"] == "STATIC"
    assert row["in_experiments"] == [1] and json.loads(row["traits"]) == {"plan": "pro"}


def test_2295_org_webhook_delivers_both_audit_and_flag_updated():
    kind, row = parse.org_rows((FX2 / "audit.json").read_bytes(), NOW)
    assert kind == "audit" and row["related_object_type"] == "FEATURE_STATE" and "checkout_button" in row["log"]
    kind, row = parse.org_rows((FX2 / "flag_updated.json").read_bytes(), NOW)
    assert kind == "flag_change" and row["changed_at"] == "2026-11-26T17:32:41.050351Z"
    assert json.loads(row["previous_state"])["feature_state_value"] == "control"
    assert json.loads(row["new_state"])["feature_state_value"] == "new_default"
