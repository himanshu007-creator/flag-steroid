"""Slack incoming webhook only (D31). Three message kinds:
 1. check transitions (never per run; flap guard = STEROID_NOTIFY_FLAP_RUNS consecutive runs),
 2. FLAG_UPDATED before→after diff with a deep link (Flagsmith #687),
 3. the follow-up impact line "moved N identities" counted from identity_value_change after STEROID_IMPACT_DELAY_S.
The URL is the secret; stored in steroid_meta by `steroid notify add` or STEROID_SLACK_WEBHOOK_URL. One retry on 429/5xx/network."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random

import httpx

from .. import db
from ..config import settings

log = logging.getLogger("steroid.notify")
FLAP_RUNS = int(os.environ.get("STEROID_NOTIFY_FLAP_RUNS", "2"))
IMPACT_DELAY_S = int(os.environ.get("STEROID_IMPACT_DELAY_S", "3600"))


async def target() -> str | None:
    url = os.environ.get("STEROID_SLACK_WEBHOOK_URL")
    if url:
        return url
    row = await db.fetch_one("select value from steroid_meta where key = 'slack_webhook_url'")
    return row["value"] if row else None


async def set_target(url: str | None) -> None:
    if url:
        await db.execute("insert into steroid_meta (key, value) values ('slack_webhook_url', :u) on conflict (key) do update set value = excluded.value", u=url)
    else:
        await db.execute("delete from steroid_meta where key = 'slack_webhook_url'")


async def post(payload: dict, url: str | None = None) -> bool:
    url = url or await target()
    if not url:
        log.info("no Slack target; would post: %s", payload.get("text", "")[:120])
        return False
    async with httpx.AsyncClient(timeout=httpx.Timeout(10, connect=5)) as c:
        for attempt in range(2):
            try:
                r = await c.post(url, json=payload)
                if r.status_code < 300:
                    return True
                if r.status_code in (400, 403, 404):  # invalid_payload / no_text / invalid_token: never retry
                    log.warning("slack rejected: %s %s", r.status_code, r.text[:120])
                    return False
                await asyncio.sleep(float(r.headers.get("retry-after", min(8, 2 ** attempt) * random.random())))
            except httpx.HTTPError as e:
                log.warning("slack post failed: %s", e)
                await asyncio.sleep(1)
    await db.execute("insert into notify_deadletter (target, status, attempts, body, failed_at) values ('slack', null, 2, cast(:b as jsonb), now())", b=json.dumps(payload))
    return False


# ---- 1. check transitions -------------------------------------------------------------------------------------------
async def record_transitions(report: dict) -> list[dict]:
    """Update check_state from a report; return the transitions that crossed the flap guard."""
    x = report["experiment"]
    fired = []
    for c in report["checks"]:
        prev = await db.fetch_one("select status, consecutive, since from check_state where experiment_id = :x and check_name = :c", x=x["id"], c=c["name"])
        if prev is None:
            await db.execute("insert into check_state (experiment_id, check_name, status, since, consecutive) values (:x, :c, :s, now(), 1)", x=x["id"], c=c["name"], s=c["status"])
            continue
        if prev["status"] == c["status"]:
            await db.execute("update check_state set consecutive = least(consecutive + 1, 1000000) where experiment_id = :x and check_name = :c", x=x["id"], c=c["name"])
            continue
        # status differs from the recorded one: count how many consecutive runs we have seen the new status (stored negative = pending)
        pending = -(prev["consecutive"]) if prev["consecutive"] < 0 else 0
        pending += 1
        if pending >= FLAP_RUNS:
            await db.execute("update check_state set status = :s, since = now(), consecutive = 1 where experiment_id = :x and check_name = :c", x=x["id"], c=c["name"], s=c["status"])
            fired.append({"experiment": x, "check": c, "from": prev["status"], "to": c["status"]})
        else:
            await db.execute("update check_state set consecutive = :p where experiment_id = :x and check_name = :c", x=x["id"], c=c["name"], p=-pending)
    return fired


def card(emoji: str, title: str, fields: list[tuple[str, str]] | None = None,
         body: str = "", context: str = "", actions: list[tuple[str, str]] | None = None) -> dict:
    """One shape for every notice we post, so a channel reads consistently.

    `text` is the notification preview and the fallback for clients that cannot render blocks.
    """
    fields = fields or []
    plain = f"{title}" + (" — " + body if body else "")
    if fields:
        plain += " · " + " · ".join(f"{k}: {v}" for k, v in fields)
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": f"{emoji} *{title}*" + (f"\n{body}" if body else "")}}]
    if fields:
        blocks.append({"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{k}*\n{v}"} for k, v in fields[:10]]})
    if context:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": context}]})
    if actions:
        blocks.append({"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": label}, "url": url} for label, url in actions]})
    return {"text": plain, "blocks": blocks}


def transition_message(t: dict) -> dict:
    x, c = t["experiment"], t["check"]
    url = f"{settings().steroid_public_url.rstrip('/')}/experiments/{x['id']}"
    emoji = {"FAIL": ":red_circle:", "WARN": ":large_yellow_circle:", "PASS": ":large_green_circle:", "SKIP": ":white_circle:"}[t["to"]]
    text = f"{emoji} {x['name']} · {c['name']}: {t['from']} → {t['to']} — {c['why']}"
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": f"Experiment health: {t['to']}"}},
              {"type": "section", "text": {"type": "mrkdwn", "text": f"*{x['name']}* (#{x['id']}, {x['status']}) · check *{c['name']}*: `{t['from']}` → `{t['to']}`\n{c['why']}"}}]
    if c.get("fix_hint"):
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f":wrench: {c['fix_hint']}"}})
    blocks.append({"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Open in flag-steroid"}, "url": url}]})
    return {"text": text, "blocks": blocks}


async def notify_report(report: dict) -> int:
    n = 0
    for t in await record_transitions(report):
        n += bool(await post(transition_message(t)))
    return n


# ---- 2. FLAG_UPDATED diff ------------------------------------------------------------------------------------------
def _val(state: dict | None) -> str:
    if not state:
        return "—"
    v = state.get("feature_state_value")
    s = f"`{v}`" if v is not None else "`null`"
    s += " on" if state.get("enabled") else " off"
    mv = state.get("multivariate_feature_state_values") or []
    if mv:
        s += " · split " + ", ".join(f"{(m.get('multivariate_feature_option') or {}).get('value')}={m.get('percentage_allocation')}%" for m in mv)
    return s


def diff_message(change: dict, flagsmith_ui: str, project_id: int | None) -> dict:
    prev, new = change.get("previous_state") or {}, change.get("new_state") or {}
    prev = prev if isinstance(prev, dict) else json.loads(prev)
    new = new if isinstance(new, dict) else json.loads(new)
    scope = "environment default"
    seg = (new.get("feature_segment") or prev.get("feature_segment") or {})
    if seg:
        scope = f"segment override `{(seg.get('segment') or {}).get('name')}`"
    if new.get("identity") or prev.get("identity"):
        scope = f"identity override `{new.get('identity_identifier') or prev.get('identity_identifier')}`"
    env = (new.get("environment") or prev.get("environment") or {})
    feature = (new.get("feature") or prev.get("feature") or {})
    link = f"{flagsmith_ui.rstrip('/')}/project/{project_id or (feature.get('project') or {}).get('id')}/environment/{change.get('env_key') or ''}/features?feature={feature.get('id')}"
    risk = change.get("risk") or {}
    badge = f" · risk {risk['score']} ({risk['band']}: {risk['why']})" if risk else ""
    text = f"{change['event_type']} {feature.get('name')} in {env.get('name')} by {change.get('changed_by')}: {_val(prev)} → {_val(new)} ({scope}){badge}"
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f":flags: *{feature.get('name')}* · {env.get('name')} · {scope}\n{_val(prev)} → {_val(new)}\nby {change.get('changed_by')} at {change.get('changed_at')}"}},
              *([{"type": "context", "elements": [{"type": "mrkdwn", "text": f"{':red_circle:' if risk['band']=='high' else ':large_yellow_circle:' if risk['band']=='medium' else ':large_green_circle:'} *risk {risk['score']}/100* · {risk['why']}"}]}] if risk else []),
              {"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Open flag in Flagsmith"}, "url": link},
                                               {"type": "button", "text": {"type": "plain_text", "text": "Who flipped? (flag-steroid)"}, "url": f"{settings().steroid_public_url.rstrip('/')}/flags/{feature.get('name')}?env={change.get('environment_id')}"}]}]
    return {"text": text, "blocks": blocks}


async def impact_count(feature: str, env_id: int, since, until) -> int:
    row = await db.fetch_one("select count(distinct identity) as n from identity_value_change where env_id = :e and feature = :f and cause = 'config' and changed_at > :s and changed_at <= :u",
                             e=env_id, f=feature, s=since, u=until)
    return int(row["n"]) if row else 0


async def on_flag_change(change: dict) -> None:
    """Called by the ingest writer for every FLAG_UPDATED/FLAG_DELETED row. Posts the diff now and the impact line later."""
    if not await target():
        return
    env = await db.fetch_one("select api_key, project_id, name from fs_environment where id = :e", e=change.get("environment_id"))
    change = {**change, "env_key": env["api_key"] if env else ""}
    await post(diff_message(change, settings().flagsmith_ui_url, env["project_id"] if env else None))
    for g in change.get("guards") or []:
        await post({"text": g.text})
    asyncio.get_running_loop().create_task(_impact_later(change))


async def _impact_later(change: dict) -> None:
    from datetime import UTC, datetime, timedelta

    await asyncio.sleep(IMPACT_DELAY_S)
    t0 = change["changed_at"] if isinstance(change["changed_at"], datetime) else datetime.fromisoformat(str(change["changed_at"]).replace("Z", "+00:00"))
    n = await impact_count(change["feature"], change["environment_id"], t0, datetime.now(UTC) + timedelta(seconds=1))
    mins = IMPACT_DELAY_S // 60 or 1
    await post({"text": f":bar_chart: {change['feature']}: the change at {t0:%H:%M}Z moved {n} observed remote-eval identities to a new value within {mins} min"})
