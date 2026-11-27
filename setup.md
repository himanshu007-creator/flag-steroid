# Self-hosting flag-steroid

flag-steroid runs as one container beside the Flagsmith you already run. It needs four environment
variables and a volume. There is no CLI step: it wires both Flagsmith webhooks itself on first boot, and
`/setup` in the UI shows you what is still missing.

- [The short version](#the-short-version)
- [Every variable](#every-variable)
- [Platform notes](#platform-notes-porter-railway-fly-render)
- [If Flagsmith cannot reach you](#if-flagsmith-cannot-reach-you)
- [What it wires, and what it writes](#what-it-wires-and-what-it-writes)
- [MCP](#mcp)
- [Upgrading](#upgrading)
- [Troubleshooting](#troubleshooting)

---

## The short version

```sh
docker run -d --name flag-steroid -p 8088:8088 -v steroid-data:/data \
  -e FLAGSMITH_API_URL=https://flags.your-company.internal \
  -e FLAGSMITH_MASTER_API_KEY=... \
  -e STEROID_PUBLIC_URL=http://flag-steroid.internal:8088 \
  -e STEROID_DATABASE_URL=postgresql://user:pass@host:5432/steroid \
  -e FLAGSMITH_UI_URL=https://flags.your-company.internal \
  ghcr.io/himanshu007-creator/flag-steroid:latest
```

Open `http://localhost:8088`. If something is missing you land on `/setup`, which lists exactly which
variable is unset and polls until the stack is green.

Prefer compose, including a Postgres for it:

```sh
cp .env.example .env     # fill in the four REQUIRED values
docker compose -f docker-compose.standalone.yml up -d
```

You need a Postgres for flag-steroid's own data. It is separate from Flagsmith's database and holds every
evaluation, change and verdict. Any Postgres 14+ works; the standalone compose file brings one with it.

## Every variable

| variable | required | what breaks without it |
|---|---|---|
| `FLAGSMITH_API_URL` | **yes** | nothing syncs; no flags, segments or experiments |
| `FLAGSMITH_MASTER_API_KEY` | **yes** | nothing syncs, and revert, archive and the kill-switch cannot write |
| `STEROID_PUBLIC_URL` | **yes** | Flagsmith has nowhere to post webhooks, so no evaluations and no changes arrive |
| `STEROID_DATABASE_URL` | **yes** | nothing persists |
| `FLAGSMITH_UI_URL` | no | "open in Flagsmith" links point nowhere useful |
| `FLAGSMITH_DATABASE_URL` | no | experiment results cannot be reconciled against the raw event table, and the webhook SQL fallback is unavailable |
| `STEROID_WEBHOOK_SECRET` | no | one is generated into `/data` on first run |
| `STEROID_GUARD_TOKEN` | no | one is generated into `/data` on first run |
| `STEROID_SLACK_WEBHOOK_URL` | no | no Slack notices, unless you set a target in Settings |
| `STEROID_IDENTITY_RETENTION_DAYS` | no | defaults to 14; rollups and change history are kept regardless |
| `STEROID_DEBT_MIN_DAYS` | no | defaults to 7, the evidence needed before the debt board says REMOVE |
| `STEROID_SYNC_INTERVAL_S` | no | defaults to 60 |

The master API key comes from Flagsmith under **Organisation Settings → API Keys**. flag-steroid reads with
it, and writes only the things listed in [what it writes](#what-it-wires-and-what-it-writes).

**Mount a volume at `/data`.** It holds the generated webhook secret and guardrail token. Lose it and the
webhooks Flagsmith already has will fail signature verification until you re-run bootstrap.

## Platform notes: Porter, Railway, Fly, Render

The whole setup is image plus environment variables, so any of these work the same way:

1. Point the service at `ghcr.io/himanshu007-creator/flag-steroid` and pick a tag. Use a real version
   rather than `latest` so a redeploy is predictable.
2. Paste the four required variables into the environment panel.
3. Attach a Postgres and set `STEROID_DATABASE_URL` to its connection string.
4. Mount a persistent volume at `/data`.
5. Expose port `8088`. Set `STEROID_PUBLIC_URL` to the URL the platform gives you, because that is where
   Flagsmith will post.

Deploy, open the service, and `/setup` tells you whether Flagsmith can actually reach it.

## If Flagsmith cannot reach you

Flagsmith refuses webhook URLs that resolve to private addresses (`validate_no_internal_address`, with no
allowlist today). If flag-steroid sits on an internal network, you have three options, in order of
preference:

1. **Give it a hostname Flagsmith can resolve.** Even an internal DNS name on the same network is fine; the
   check is about address ranges, not reachability.
2. **Set `FLAGSMITH_DATABASE_URL`.** Bootstrap falls back to inserting the two webhook rows directly into
   Flagsmith's database. This needs write access to `webhook_webhookconfiguration` and
   `organisations_organisationwebhook`.
3. **Insert them yourself.** `steroid bootstrap --print-sql` prints the exact statements, or add the
   webhooks by hand in the Flagsmith UI:
   - Environment → Integrations → Webhooks → `{STEROID_PUBLIC_URL}/ingest/identity`
   - Organisation Settings → Webhooks → `{STEROID_PUBLIC_URL}/ingest/flagsmith`

   Use the same secret in both. Find it with `docker exec flag-steroid cat /data/credentials.json`, or set
   `STEROID_WEBHOOK_SECRET` yourself beforehand.

Behind a reverse proxy, forward the request body unmodified. The signature is computed over the raw bytes,
so a proxy that reformats JSON will cause every webhook to fail verification.

## What it wires, and what it writes

On first boot, if credentials are present, flag-steroid runs bootstrap once and records that it did. It is
idempotent, so a restart will not duplicate anything. It creates:

- one **identity webhook** per environment, pointed at `/ingest/identity`
- one **organisation webhook**, pointed at `/ingest/flagsmith`
- a **warehouse connection** per environment, so Flagsmith stores experiment events in its own database

Those are the only things it creates unasked. Beyond them it writes to Flagsmith only when you click:

| action | what it does |
|---|---|
| Revert, on Changes | restores the environment default to the previous value |
| Apply, on a flag page | sets the environment default you typed, behind a confirm |
| Archive, on the debt board | archives the feature in Flagsmith |
| Guardrail kill-switch | disables an **armed** flag, dry-run by default |

Segment and identity overrides are read-only and deep-link to Flagsmith. The MCP server never writes at all.

## MCP

Point an agent at your flags:

```jsonc
// Claude Desktop or Cursor
{ "mcpServers": { "flag-steroid": { "command": "steroid", "args": ["mcp"] } } }
```

A deployed container serves the same fifteen tools over streamable HTTP at `{STEROID_PUBLIC_URL}/mcp`.
Everything reads; `propose_flag_change` hands back a link for a human to confirm.

Put the endpoint behind your own auth if the container is reachable from outside your network. It exposes
the same data as the UI, which has no login.

## Upgrading

```sh
docker pull ghcr.io/himanshu007-creator/flag-steroid:latest
docker compose -f docker-compose.standalone.yml up -d
```

The schema is applied at startup and is additive, so a rolling restart is safe. Keep the `/data` volume.

## Troubleshooting

Start with the built-in checks. They are the same rows the Doctor page shows:

```sh
docker exec flag-steroid steroid doctor
```

| symptom | likely cause |
|---|---|
| Doctor says the API check fails | `FLAGSMITH_API_URL` wrong, or the master key lacks organisation access |
| No evaluations, everything else green | only **remote** evaluations reach the webhook. Local evaluation and `/flags/` calls are invisible by design. Use `POST /api/v1/identities/` |
| Webhooks created but nothing arrives | Flagsmith's task processor is not running, or a proxy is rewriting the body and breaking the signature |
| Audit webhook missing | the organisation webhook is separate from the per-environment one; re-run `steroid bootstrap` |
| Experiments page empty | `EXPERIMENTATION_ENABLED` is not set on Flagsmith |
| Experiment numbers will not reconcile | `FLAGSMITH_DATABASE_URL` is unset, so the raw event table cannot be read |
| Signature failures after a redeploy | the `/data` volume was not persisted, so the secret was regenerated |

`steroid doctor --json` exits non-zero when any check fails, which makes it usable as a readiness probe.
