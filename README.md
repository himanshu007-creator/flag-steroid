# flag-steroid

**Your self-hosted Flagsmith tells you what a flag is set to. flag-steroid tells you what it actually did, to whom, and why.**

One open-source container next to your Flagsmith. No licence, no public hostname, no Kafka. It listens to the webhooks Flagsmith already sends, reads the experiment events table Flagsmith already writes, and turns them into the dashboards, guards, segment analytics and agent tools Flagsmith OSS does not have.

> Unofficial community project built for the WeMakeDevs × Flagsmith hackathon (Track 03, Nov 2026). Not affiliated with Flagsmith Ltd.

![CI](https://github.com/himanshu007-creator/flag-steroid/actions/workflows/ci.yml/badge.svg) · MIT · Python 3.12 · one container · Flagsmith `2.295.2` · dark + light · MCP server included

![overview](docs/img/overview.png)

---

## Run it against your own Flagsmith

Set five environment variables on the image. There is no CLI step: flag-steroid wires both Flagsmith webhooks itself on first boot, and `/setup` shows you exactly what is still missing.

```sh
docker run -d --name flag-steroid -p 8088:8088 -v steroid-data:/data \
  -e FLAGSMITH_API_URL=https://flags.your-company.internal \
  -e FLAGSMITH_MASTER_API_KEY=... \
  -e STEROID_PUBLIC_URL=http://flag-steroid.internal:8088 \
  -e STEROID_DATABASE_URL=postgresql://user:pass@host:5432/steroid \
  -e FLAGSMITH_UI_URL=https://flags.your-company.internal \
  ghcr.io/himanshu007-creator/flag-steroid:latest
```

On Porter, Railway, Fly or Render: pick the image and tag, paste the same variables into the environment panel, mount a volume at `/data`, deploy. Nothing else. Full guide including the private-network case: **[setup.md](setup.md)**.

| variable | required | what it is for |
|---|---|---|
| `FLAGSMITH_API_URL` | yes | where flag-steroid reads flags, segments and experiments from |
| `FLAGSMITH_MASTER_API_KEY` | yes | without it nothing syncs, and revert, archive and the kill-switch cannot write |
| `STEROID_PUBLIC_URL` | yes | what Flagsmith posts webhooks to, and the guardrail URL you hand your alerting |
| `STEROID_DATABASE_URL` | yes | flag-steroid's own Postgres; holds every evaluation, change and verdict |
| `FLAGSMITH_UI_URL` | no | target of every "open in Flagsmith" link |
| `FLAGSMITH_DATABASE_URL` | no | read access to the events table; without it experiment results cannot be reconciled |
| `STEROID_WEBHOOK_SECRET` | no | HMAC verified on every incoming webhook; generated on first run if unset |
| `STEROID_SLACK_WEBHOOK_URL` | no | or set it in Settings, which also sends a test message |

Flagsmith refuses webhook URLs on private networks (`validate_no_internal_address`, no allowlist yet). If your `STEROID_PUBLIC_URL` is internal, set `FLAGSMITH_DATABASE_URL` too and bootstrap inserts the two webhook rows directly, or run `steroid bootstrap --print-sql` and paste them yourself. [setup.md](setup.md) covers all three routes.

flag-steroid only, with a Postgres for it, pointed at your Flagsmith: `docker compose -f docker-compose.standalone.yml up -d`.

### Or try the whole stack in 60 seconds

```sh
git clone https://github.com/himanshu007-creator/flag-steroid && cd flag-steroid
docker compose up -d          # Flagsmith 2.295.2 + task processor + Postgres + flag-steroid + a demo app
open http://localhost:8088    # flag-steroid      http://localhost:8000  Flagsmith (demo@flag-steroid.local / FlagSteroidDemo!2026)
docker compose exec steroid steroid doctor     # is everything wired?
docker compose exec steroid steroid check 1    # the 8 checks on the demo experiment (red on purpose)
```

The demo app drives real SDK traffic with the classic mistakes baked in: a wrong-case metric, orphan conversions, an unkeyed variant, a stale flag, a drifted environment. `steroid demo-fix` repairs the variant key; `DEMO_MODE=fixed docker compose up -d demo-app` sends clean traffic.

---

## Why not just use the Flagsmith UI?

Flagsmith's UI is the source of truth for *configuration*. It cannot answer questions about *behaviour*, because the data never lands anywhere. flag-steroid keeps it.

| question | Flagsmith OSS | flag-steroid |
|---|---|---|
| Why did this one user get this value? | not available | the evaluation ladder, the traits behind it, and every past flip with a cause |
| Who is actually in this segment? | the rules, not the members | live reach, Flagsmith's own count beside it, and the overlap between segments |
| What would this rule hit if I saved it? | find out afterwards | the estimate before you save, with gained and lost |
| What changed, and how risky was it? | audit log is a paid tier, and carries no diff | before/after, a 0–100 risk score, blast radius, and one-click revert |
| Which flags can I delete? | age-based, paid | evidence-based, from what each flag actually served |
| Do my environments agree? | compare manually | a matrix that watches it |
| Can I trust these experiment results? | the survivors of its own query | eight checks on what that query silently dropped |
| Can an alert turn a flag off? | not in OSS | an armed kill-switch, dry-run by default |

You can also flip a flag from here, so the daily loop no longer needs two tabs. It is the environment default only, behind a confirm that names the before and after, and it comes straight back through the audit webhook with a risk score like any other change.

---

## What you get

### Flags: what is on, for whom, right now
![flags](docs/img/flags.png)

Per flag: variant split across observed identities, reason mix (default · segment · split · identity override), 24 h traffic, flips, last change, and a status that is **evaluation-based**, not change-based: new · active · launched (one value for 30 days) · inactive (no evaluations in 7 days). Click through for per-value time series with change markers, a segment→value Sankey, rollout integrity against the configured split, and the audience.

### Segments: who is really in there
![segments](docs/img/segments.png)

Each segment's own rules replayed against the latest traits of every observed identity, next to the membership Flagsmith reported, so a gap is visible. Plus the flags the segment actually decided in the last 24 hours, and a matrix of how segments overlap. None of this exists in Flagsmith.

### Traits: the blast radius of a trait
![traits](docs/img/traits.png)

Every trait key, how many identities carry it, its value distribution, and which segments depend on it. A trait nothing depends on is free to change; one with three dependants moves people across three boundaries at once.

### Live: every evaluation, as it happens
![live](docs/img/live.png)

Server-sent events, dense rows, click any row for the full evaluation. Flagsmith fires the webhook and forgets it; since 2.295 each flag carries a reason, and we keep it.

### Identities: what did this user get, and why did it flip
![identity](docs/img/identity.png)

Replay any identity at any point in time. Every value change is attributed to a cause: a trait change, a config change linked to its audit entry, an identity override, or an experiment.

### Changes: what changed, who did it, how risky
![changes](docs/img/changes.png)

Before and after, a 0–100 risk score from traffic, blast radius, flip, environment, hour and staleness, how many identities it moved within the hour, five incident-derived guards, CSV export for evidence, and Revert.

### Debt: which flags can I delete?
![debt](docs/img/debt.png)

Evidence-based verdicts: REMOVE (one value served to everyone, no change, no experiment) · INACTIVE · PERMANENT? · ACTIVE, with what to hardcode and one-click archive in Flagsmith.

### Drift: do my environments agree?
![drift](docs/img/drift.png)

### What-if: who would this rule hit?
![whatif](docs/img/whatif.png)

Build a rule with Flagsmith's own operators and see the audience before you save it, including who you would gain and lose against an existing segment.

### Experiments: can I trust these results?
![experiment](docs/img/experiment.png)

Eight checks that first reproduce Flagsmith's own results query (same window, same quarantine rule, same join) and then report what it silently drops.

| # | check | what breaks in Flagsmith (verified on 2.295.2) | fix |
|---|---|---|---|
| 1 | variant key | An option created via API has `key: null`; the Python SDK drops every exposure for that arm | set the key (`PATCH mv-options/{id}/` 500s on 2.295.2, [#8901](https://github.com/Flagsmith/flagsmith/issues/8901)) |
| 2 | metric alive | A metric with no events shows an empty results page forever | wire `trackEvent`, enable events |
| 3 | name/case | `Purchase` ≠ `purchase`, silently ignored | rename the event |
| 4 | orphans | Conversions without a prior exposure for that identity are dropped | track with the same identifier, after the exposure |
| 5 | duplicate exposures | Flagsmith never deletes events; clients re-send | dedupe or `steroid prune` |
| 6 | stuck rollout override | Pausing leaves the rollout's segment override live; edits to the default reach nobody ([#9120](https://github.com/Flagsmith/flagsmith/issues/9120)) | delete the override or complete with a decision |
| 7 | dead config | Variants and segment overrides no identity can reach | remove them |
| 8 | split drift | `srm_p_value` is `null` for experiment rollouts today | χ² against the rollout split |

Reconciliation: on the recorded synthetic set our query returns `control 150/11`, `variant_a 155/19`, `excluded 5`, exactly Flagsmith's numbers; on the live demo both columns match. The page adds cumulative exposure per variant, conversion rates with 95 % intervals, and a radar over the eight checks.

### Guardrail: an alert turns a flag off
![guard](docs/img/guard.png)

`POST /guard/<token>` from Alertmanager, Grafana, Sentry or any JSON disables an **armed** flag. Dry-run is the default, re-enable is always manual, and a "send test alert" button on the page runs the real pipeline without touching Flagsmith.

### Doctor: is it actually wired?
![doctor](docs/img/doctor.png)

Where every self-hosting thread starts: webhooks, task processor, events table, traffic.

---

## MCP: point an agent at your flags

Flagsmith ships an MCP server for configuration. This one serves **evidence**, so an agent can diagnose a rollout instead of just reading settings.

```jsonc
// Claude Desktop / Cursor — stdio
{ "mcpServers": { "flag-steroid": { "command": "steroid", "args": ["mcp"] } } }
```

A deployed container serves the same tools over streamable HTTP at `{STEROID_PUBLIC_URL}/mcp`.

Fifteen tools: `why_this_value` · `identity_state` · `flag_report` · `list_flags` · `segment_reach` · `trait_inventory` · `what_if` · `flag_debt` · `environment_drift` · `recent_changes` · `list_experiments` · `check_experiment` · `health` · `list_environments` · `propose_flag_change`.

Scope is **read and propose**. Every tool reads; `propose_flag_change` returns the current state and a link a human clicks, because a tool call has no confirm dialog in front of it the way the UI does. The in-app ⌘K assistant calls the same registry, so an agent and the UI can never drift apart.

---

## CLI

```
steroid doctor                 steroid check <exp> [--json --strict]   steroid stale
steroid identity <id> [--at]   steroid why --identifier u --feature f  steroid replay <id> --write flags.local.json
steroid combos --top 10        steroid prune [--yes]                   steroid notify add <slack-webhook>
steroid mcp                    steroid explain <check|identity>        steroid bootstrap [--demo | --print-sql]
```

`steroid replay` writes the exact flag state a user saw as a bootstrap JSON, so a developer can run the app as that user. `steroid combos` prints the real flag-state tuples by identity count, so QA tests the five combinations covering 95 % of users instead of 2ⁿ. `steroid check --json --strict` exits 1/2 for CI.

---

## What it does not do

- Only **remote evaluations** reach the identity webhook (`POST /identities/`). Local evaluation and `/flags/` calls are invisible. Every count says "observed remote-eval identities".
- Identity events are kept 14 days by default; value changes, hourly rollups and change history are kept.
- It writes to Flagsmith only for: the two webhook rows at bootstrap, the demo's variant key, and actions you click — revert, archive, the guardrail kill-switch, and the environment-default toggle on the flag page. Segment and identity overrides stay read-only and deep-link to Flagsmith.
- MCP never writes. `propose_flag_change` hands back a link for a human.
- AI is optional and read-only (bring your own key, kept in the browser tab). Every AI control renders a deterministic twin from the same data without a key.

## Upstream

- [Flagsmith/flagsmith#8901](https://github.com/Flagsmith/flagsmith/issues/8901) + [PR #8902](https://github.com/Flagsmith/flagsmith/pull/8902): `PATCH mv-options/{id}/` 500 (found during the spike).
- [#9120](https://github.com/Flagsmith/flagsmith/issues/9120): stuck rollout override after pause, reproduced on 2.295.2 (`scripts/verify_flagsmith.py`).
- Pending: an allowlist for `validate_no_internal_address` so sidecars on the same Docker network can receive webhooks.

## How it works

One FastAPI process. `/ingest/*` verifies the HMAC on the raw bytes, persists every POST byte-exact, answers 202 in under 100 ms and never 5xx. A writer dedupes, parses, rolls up `flag_eval_hourly`, rebuilds `identity_value_change` per identity (order-insensitive), scores and guards each change, fans out to SSE and Slack. A sync loop mirrors config and Flagsmith's stored results through the Management API every 60 s. Checks run against Flagsmith's `experimentation_sdkexperimentationevent` table directly. Segment reach and trait analytics are computed locally from trait snapshots with Flagsmith's own operator semantics, so they cost no API calls.

Postgres, SQLAlchemy Core, Jinja + htmx, uPlot for time series, ECharts for Sankey, radar, funnel and heatmaps, inline SVG for the rest, Typer CLI, vendored Lottie. No build step, no CDN, no telemetry. `scripts/overflow.py` asserts no page scrolls sideways at 1280 and 390 px.

MIT.
