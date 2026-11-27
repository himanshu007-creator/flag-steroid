"""MCP server over flag-steroid's evidence.

Flagsmith ships its own MCP server for *configuration*: what a flag is set to, and changing it. This one
answers the questions configuration cannot — what a flag actually served, to whom, and why it changed —
by exposing the same insight functions the web UI uses.

Scope is deliberately read-and-propose. Every tool reads; `propose_flag_change` returns the current state and
a link a human clicks, because an agent calling a tool has no confirm dialog in front of it the way the UI does.

Two transports, same tools:
    steroid mcp                      stdio, for Claude Desktop and Cursor
    GET/POST {public_url}/mcp        streamable HTTP, served by the running container
"""
from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from . import db, doctor
from .checks import runner
from .config import settings
from .insights import aggregates, rules, value_change, why
from .insights import segments as seg_insights

INSTRUCTIONS = """flag-steroid is a sidecar for a self-hosted Flagsmith. It records every flag evaluation with the
reason Flagsmith chose it, attributes every per-identity value change to a cause, scores every config change for
risk, and checks experiment results against the raw event table.

Use it to answer questions Flagsmith's own API cannot: why a specific user got a specific value, what a flag has
really been serving, who a segment actually reaches, which flags are safe to delete, and whether environments agree.

These tools read. To change a flag, call propose_flag_change and give the human the link it returns."""

server: MCPServer = MCPServer(
    name="flag-steroid",
    title="flag-steroid · Flagsmith evidence",
    instructions=INSTRUCTIONS,
    version="0.1.0",
    website_url="https://github.com/himanshu007-creator/flag-steroid",
)


HISTORY_LIMIT = 25


def _trim(rows: list, limit: int = HISTORY_LIMIT) -> dict:
    """Agents pay for every token of a tool result. A busy identity in the demo has ~600 value changes, which
    is a quarter of a megabyte of JSON, so return the most recent slice and say how much was left out."""
    rows = list(rows or [])
    out: dict = {"items": rows[-limit:] if len(rows) > limit else rows, "total": len(rows)}
    if len(rows) > limit:
        out["truncated"] = f"showing the {limit} most recent of {len(rows)}"
    return out


async def _env_id(env: str | int | None) -> int:
    """Accept an environment id, a name or nothing, and return an id."""
    if isinstance(env, int):
        return env
    if env:
        row = await db.fetch_one("select id from fs_environment where name ilike :n or api_key = :n or cast(id as text) = :n", n=str(env))
        if row:
            return row["id"]
    row = await db.fetch_one("select id from fs_environment order by id limit 1")
    return row["id"] if row else 0


@server.tool(description="List the environments flag-steroid is observing, with their Flagsmith project.")
async def list_environments() -> dict:
    return {"environments": await db.fetch_all("select id, name, api_key, project_id, project_name from fs_environment order by id")}


@server.tool(description="Why does one identity get one flag's value right now? Returns the evaluation ladder "
                         "(identity override, segment, percentage split or environment default), the traits and "
                         "segments behind it, every past value change with its attributed cause, and the config "
                         "changes that could explain them.")
async def why_this_value(identifier: str, feature: str, env: str | int | None = None) -> dict:
    e = await _env_id(env)
    card = await why.card(e, identifier, feature)
    if not card:
        return {"error": f"no evaluation of {feature} seen for {identifier} in environment {e}. "
                         "Only remote evaluations (POST /identities/) reach the webhook."}
    card["history"] = _trim(card.get("history"))
    return card


@server.tool(description="Everything flag-steroid knows about one identity: the flags it last received with the "
                         "reason for each, its traits and segment membership, and its full value-change timeline "
                         "with a cause per change (trait, config, override, experiment).")
async def identity_state(identifier: str, env: str | int | None = None) -> dict:
    e = await _env_id(env)
    st = await db.fetch_one("select received_at, traits, segments, flags from identity_event "
                            "where environment_id = :e and identity = :i order by received_at desc limit 1", e=e, i=identifier)
    if st:
        st["reasons"] = [{"feature": f["feature"], "value": f.get("value"), **why.ladder(f, st["segments"])} for f in st["flags"]]
    return {"identity": identifier, "environment": e, "state": st,
            "changes": _trim(await value_change.timeline(e, identifier))}


@server.tool(description="What a flag has actually been serving: value split, which rung of the evaluation ladder "
                         "decided it, hourly volume, the changes made to it with how many identities each moved, "
                         "rollout integrity against the configured split, and a sample of the audience.")
async def flag_report(feature: str, env: str | int | None = None, hours: int = 48) -> dict:
    e = await _env_id(env)
    d = await aggregates.flag_detail(e, feature, hours)
    return {"feature": feature, "environment": e, "values": d["vals"], "total_evaluations": d["total"],
            "reason_mix": {k: sum(v) for k, v in d["kind_series"].items()},
            "changes": d["changes"][-15:], "segments": d["segments"], "rollout_integrity": d["integrity"],
            "audience_sample": d["audience"][:20], "unknown_flips_7d": d["unknown_flips"]}


@server.tool(description="Every flag in an environment with its 24h value split, reason mix, evaluation count, "
                         "flip count and lifecycle status. The fastest way to see what is live.")
async def list_flags(env: str | int | None = None) -> dict:
    e = await _env_id(env)
    cards = await aggregates.flag_cards(e)
    return {"environment": e, "flags": [{k: c[k] for k in ("name", "status", "evals", "identities", "share", "kinds", "flips", "load_bearing")} for c in cards]}


@server.tool(description="Who each segment actually reaches. Replays the segment's own rules against the latest "
                         "traits of every observed identity, compares that with the membership Flagsmith reported, "
                         "lists the flags the segment really decided in the last 24h, and shows pairwise overlap. "
                         "Flagsmith shows none of this.")
async def segment_reach(env: str | int | None = None) -> dict:
    e = await _env_id(env)
    d = await seg_insights.reach(e)
    segs = [{k: s[k] for k in ("id", "name", "summary", "traits", "match", "pct", "observed", "decides", "last_changed")} for s in d["segments"]]
    return {"environment": e, "observed_identities": d["total"], "segments": segs,
            "overlap": seg_insights.overlap(d["segments"])}


@server.tool(description="Every trait key with how many identities carry it, its value distribution, and which "
                         "segments depend on it. The dependent segments are the blast radius of changing that trait.")
async def trait_inventory(env: str | int | None = None) -> dict:
    e = await _env_id(env)
    rows = await seg_insights.trait_table(e)
    return {"environment": e, "traits": [{k: r[k] for k in ("key", "identities", "distinct_values", "top", "segments")} for r in rows]}


@server.tool(description="Estimate who a segment rule would hit BEFORE it is saved in Flagsmith. Conditions are "
                         "[{property, operator, value}] ANDed together, using Flagsmith's own operators (EQUAL, "
                         "NOT_EQUAL, CONTAINS, IN, GREATER_THAN, REGEX, IS_SET, …). Pass compare_to_segment to see "
                         "who would be gained and lost against an existing segment.")
async def what_if(conditions: list[dict], env: str | int | None = None, compare_to_segment: int | None = None) -> dict:
    e = await _env_id(env)
    bad = [c for c in conditions if c.get("operator") and c["operator"] not in rules.OPERATORS]
    if bad:
        return {"error": f"unsupported operator(s): {[c['operator'] for c in bad]}", "supported": rules.OPERATORS}
    return await aggregates.whatif(e, conditions, compare_to_segment)


@server.tool(description="Which flags can be deleted, judged by what they actually served rather than when they "
                         "were last edited. Each verdict (REMOVE, INACTIVE, PERMANENT?, ACTIVE) comes with the "
                         "evidence behind it.")
async def flag_debt(env: str | int | None = None, days: int = 30) -> dict:
    e = await _env_id(env)
    rows = await aggregates.debt(e, days)
    return {"environment": e, "window_days": days,
            "flags": [{k: r[k] for k in ("name", "verdict", "why", "evals", "served", "last_change", "age_days", "fix")} for r in rows]}


@server.tool(description="Where environments disagree: the same flag serving different values or states across "
                         "environments, with the change that caused it.")
async def environment_drift(project: int = 0) -> dict:
    d = await aggregates.drift(project or ((await db.fetch_one("select min(project_id) as p from fs_environment")) or {}).get("p") or 0)
    return {"environments": d["envs"], "drifted": d["drifted"],
            "flags": [{"feature": r["feature"], "drifted": r["drifted"],
                       "values": {c["env"]: (c["state"] and {"value": c["state"]["value"], "enabled": c["state"]["enabled"],
                                                             "segment_overrides": c["state"]["segment_overrides"]}) for c in r["cells"]},
                       "since": r["since"], "who": r["who"]} for r in d["rows"]]}


@server.tool(description="Recent flag changes with before and after, who made them, how many identities each moved "
                         "within the hour, and a 0-100 risk score with its breakdown. Flagsmith's audit log is a "
                         "paid tier and carries no diff.")
async def recent_changes(limit: int = 20) -> dict:
    rows = await aggregates.changes_feed(limit)
    return {"changes": [{"id": c["id"], "feature": c["feature"], "environment": c["env"], "event": c["event_type"],
                         "changed_by": c["changed_by"], "changed_at": c["changed_at"],
                         "before": c["previous_state"], "after": c["new_state"], "risk": c["risk"]} for c in rows]}


@server.tool(description="List experiments with status and the result of their last check run.")
async def list_experiments() -> dict:
    return {"experiments": await db.fetch_all(
        "select x.id, x.name, x.status, f.name as feature, e.name as environment, "
        "(select status from check_run c where c.experiment_id = x.id order by ran_at desc limit 1) as last_check "
        "from fs_experiment x join fs_feature f on f.id = x.feature_id join fs_environment e on e.id = x.environment_id order by x.id")}


@server.tool(description="Run the 8 correctness checks on one experiment and return the full report: unkeyed "
                         "variants, dead metrics, case-mismatched event names, orphan conversions, duplicate "
                         "exposures, stuck segment overrides, never-served variants and sample-ratio mismatch, "
                         "plus a reconciliation of our numbers against Flagsmith's.")
async def check_experiment(experiment: int | str) -> dict:
    exp = experiment
    if isinstance(experiment, str) and not str(experiment).isdigit():
        row = await db.fetch_one("select id from fs_experiment where name ilike :n", n=experiment)
        if not row:
            return {"error": f"no experiment named {experiment}"}
        exp = row["id"]
    return await runner.run(int(exp), persist=False)


@server.tool(description="Is this flag-steroid healthy and wired to Flagsmith? Checks the API and auth, the task "
                         "processor, both webhooks, recent traffic and the events table.")
async def health() -> dict:
    rows = await doctor.run()
    out = [{"name": r.name, "status": r.status, "detail": r.detail, "fix": r.fix} for r in rows]
    return {"ok": not any(r["status"] == "FAIL" for r in out), "checks": out}


@server.tool(description="Prepare a flag change for a human to approve. This does NOT write to Flagsmith. It returns "
                         "the current environment default, what the change would be, the risk of similar recent "
                         "changes, and a link to the flag-steroid page where a person confirms it.")
async def propose_flag_change(feature: str, env: str | int | None = None,
                              enabled: bool | None = None, value: str | None = None) -> dict:
    e = await _env_id(env)
    f = await db.fetch_one("select f.id from fs_feature f join fs_environment e on e.project_id = f.project_id "
                           "where e.id = :e and f.name = :n", e=e, n=feature)
    if not f:
        return {"error": f"no flag named {feature} in environment {e}"}
    st = await db.fetch_one("select enabled, value, segment_overrides from fs_feature_state where environment_id = :e and feature_id = :f", e=e, f=f["id"])
    env_row = await db.fetch_one("select name from fs_environment where id = :e", e=e)
    base = settings().steroid_public_url.rstrip("/")
    return {
        "wrote_anything": False,
        "reason": "flag-steroid never changes a flag from an agent call. A human confirms it in the UI.",
        "feature": feature, "environment": env_row["name"] if env_row else e,
        "current": st and {"enabled": st["enabled"], "value": st["value"], "segment_overrides": st["segment_overrides"]},
        "proposed": {"enabled": enabled, "value": value},
        "warning": "this environment looks like production" if env_row and any(w in env_row["name"].lower() for w in ("prod", "live")) else None,
        "confirm_at": f"{base}/flags/{feature}?env={e}",
    }


def stdio() -> None:
    """Entry point for `steroid mcp`."""
    server.run("stdio")


def http_app() -> Any:
    """ASGI app mounted at /mcp by the web service.

    The sub-app serves its endpoint at the root of the mount, so the full URL stays {public}/mcp rather than
    /mcp/mcp. Stateless, because the container may sit behind a load balancer with no session affinity.
    """
    return server.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True)
