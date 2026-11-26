"""Needs STEROID_DATABASE_URL. Writer persists raw rows for everything and dedupes identical identity POSTs."""
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from flag_steroid import config, db
from flag_steroid.ingest import writer

FX = Path(__file__).parent / "fixtures" / "2.290.0"


@pytest.fixture(autouse=True)
async def _schema(db_url, monkeypatch):
    monkeypatch.setenv("STEROID_DATABASE_URL", db_url)
    config.settings.cache_clear()
    db._engines.clear()
    await db.apply_schema()
    await db.execute("truncate raw_webhook, identity_event, audit_event, flag_change")
    yield
    await db.engine().dispose()


async def test_write_raw_parsed_and_dedupe():
    now = datetime.now(UTC)
    body = (FX / "identity.json").read_bytes()
    items = [writer.Item("identity", now, 1, body, {}, True), writer.Item("identity", now, 2, body, {}, True),
             writer.Item("org", now, 3, b"garbage", {}, True), writer.Item("org", now, 4, (FX / "audit.json").read_bytes(), {}, True),
             writer.Item("identity", now, 5, body, {}, False)]
    await writer.write(items)
    raw = await db.fetch_all("select seq, error from raw_webhook order by seq")
    assert [r["seq"] for r in raw] == [1, 2, 3, 4, 5]
    assert raw[2]["error"].startswith("JSONDecodeError") and raw[4]["error"] == "bad signature"
    assert (await db.fetch_one("select count(*) as n from identity_event"))["n"] == 1  # same bytes, same minute → one row
    ev = await db.fetch_one("select identity, body_hash from identity_event")
    assert ev["identity"] == "ana-0" and bytes(ev["body_hash"]) == hashlib.sha256(body).digest()
    assert (await db.fetch_one("select count(*) as n from audit_event where id=39"))["n"] == 1
    await writer.write([writer.Item("org", now, 6, (FX / "audit.json").read_bytes(), {}, True)])
    assert (await db.fetch_one("select count(*) as n from audit_event"))["n"] == 1  # audit dedupe on id
    assert json.loads((await db.fetch_one("select flags::text as f from identity_event"))["f"])[0]["feature"]
