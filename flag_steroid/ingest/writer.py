"""Accept-then-queue. Handlers enqueue (kind, received_at, seq, body, headers, sig_ok); this worker persists in batches.
Raw row first (never lose a byte), then the parsed row; a parse failure is recorded on the raw row, never raised."""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
from dataclasses import dataclass
from datetime import datetime

from .. import db
from ..insights import aggregates, value_change
from ..notify import slack
from . import bus, parse

log = logging.getLogger("steroid.ingest")


@dataclass(slots=True)
class Item:
    kind: str
    received_at: datetime
    seq: int
    body: bytes
    headers: dict
    sig_ok: bool | None


queue: asyncio.Queue[Item] = asyncio.Queue(maxsize=10_000)
_seq = itertools.count(1)


async def init_seq() -> None:
    global _seq
    row = await db.fetch_one("select coalesce(max(seq),0) as m from raw_webhook")
    _seq = itertools.count(int(row["m"]) + 1 if row else 1)


def next_seq() -> int:
    return next(_seq)


async def run() -> None:
    while True:
        items = [await queue.get()]
        try:
            async with asyncio.timeout(0.2):
                while len(items) < 500:
                    items.append(await queue.get())
        except TimeoutError:
            pass
        try:
            await write(items)
        except Exception:  # keep the loop alive; raw rows are retried next tick
            log.exception("batch write failed; %d items", len(items))
            await asyncio.sleep(1)


async def write(items: list[Item]) -> None:
    raw, idents, audits, changes, errors = [], [], [], [], {}
    for it in items:
        raw.append({"seq": it.seq, "kind": it.kind, "received_at": it.received_at, "body": it.body, "sig_ok": it.sig_ok,
                    "headers": json.dumps(it.headers), "error": None})
        if it.sig_ok is False:
            errors[it.seq] = "bad signature"
            continue
        try:
            if it.kind == "identity":
                idents.append(parse.identity_row(it.body, it.received_at, it.seq))
            else:
                kind, row = parse.org_rows(it.body, it.received_at)
                (audits if kind == "audit" else changes if kind == "flag_change" else []).append(row)
        except Exception as e:
            errors[it.seq] = f"{type(e).__name__}: {e}"[:500]
    for r in raw:
        r["error"] = errors.get(r["seq"])
    await db.execute("insert into raw_webhook (seq, kind, received_at, body, sig_ok, headers, error) "
                     "values (:seq, :kind, :received_at, :body, :sig_ok, cast(:headers as jsonb), :error)", rows=raw)
    if idents:
        await db.execute(
            "insert into identity_event (seq, received_at, environment_id, identity, body_hash, received_minute, traits, segments, flags, in_experiments) "
            "values (:seq, :received_at, :environment_id, :identity, :body_hash, :received_minute, cast(:traits as jsonb), cast(:segments as jsonb), "
            "cast(:flags as jsonb), :in_experiments) on conflict do nothing", rows=idents)
        try:
            await aggregates.rollup(idents)
        except Exception:
            log.exception("hourly rollup failed")
        for env_id, ident in {(r["environment_id"], r["identity"]) for r in idents}:
            try:
                await value_change.rebuild(env_id, ident)
            except Exception:
                log.exception("value_change rebuild failed for %s", ident)
        for r in idents:
            bus.publish(r["environment_id"], {"type": "identity", "identity": r["identity"], "environment_id": r["environment_id"], "received_at": r["received_at"],
                                              "flags": json.loads(r["flags"]), "traits": json.loads(r["traits"]),
                                              "segments": json.loads(r["segments"])})
    if audits:
        await db.execute(
            "insert into audit_event (id, created_at, log, author_email, author_id, project_id, environment_id, related_object_type, "
            "related_object_id, raw, received_at) values (:id, cast(:created_at as timestamptz), :log, :author_email, :author_id, :project_id, "
            ":environment_id, :related_object_type, :related_object_id, cast(:raw as jsonb), :received_at) on conflict do nothing", rows=audits)
        for r in audits:
            bus.publish(r["environment_id"] or 0, {"type": "audit", "id": r["id"], "log": r["log"], "at": r["created_at"]})
    if changes:
        await db.execute(
            "insert into flag_change (event_type, feature_id, feature, environment_id, changed_by, changed_at, previous_state, new_state, received_at) "
            "values (:event_type, :feature_id, :feature, :environment_id, :changed_by, cast(:changed_at as timestamptz), "
            "cast(:previous_state as jsonb), cast(:new_state as jsonb), :received_at) on conflict do nothing", rows=changes)
        for r in changes:
            bus.publish(r["environment_id"] or 0, {"type": "flag_change", "feature": r["feature"], "event_type": r["event_type"]})
            change = {**r, "previous_state": json.loads(r["previous_state"]), "new_state": json.loads(r["new_state"])}
            row = await db.fetch_one("select id from flag_change where feature_id = :f and environment_id = :e and changed_at = cast(:t as timestamptz) and event_type = :k",
                                     f=r["feature_id"], e=r["environment_id"], k=r["event_type"], t=r["changed_at"])
            change["id"] = row["id"] if row else None
            if change["id"]:  # Flagsmith emits one FLAG_UPDATED per saved field; notify once per identical outcome within 5 s
                dup = await db.fetch_one("select 1 from flag_change where id < :i and feature_id = :f and environment_id = :e and event_type = :k and changed_at > cast(:t as timestamptz) - interval '5 seconds' "
                                         "and new_state->>'feature_state_value' is not distinct from :v and new_state->>'enabled' is not distinct from :en limit 1",
                                         i=change["id"], f=r["feature_id"], e=r["environment_id"], k=r["event_type"], t=r["changed_at"],
                                         v=None if change["new_state"].get("feature_state_value") is None else str(change["new_state"].get("feature_state_value")),
                                         en=None if change["new_state"].get("enabled") is None else str(change["new_state"].get("enabled")).lower())
                if dup:
                    continue
            try:
                from ..guard import rules
                from ..insights import risk

                change["risk"] = await risk.score(change)
                if change["id"]:
                    await db.execute("update flag_change set risk = cast(:r as jsonb) where id = :i", r=json.dumps(change["risk"]), i=change["id"])
                events = await rules.on_change(change)
                await rules.record(events, change["id"])
                change["guards"] = events
            except Exception:
                log.exception("risk/guards failed")
            try:
                await slack.on_flag_change(change)
            except Exception:
                log.exception("slack diff failed")
