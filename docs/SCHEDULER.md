# Scheduler (ROADMAP H1)

A generic in-process scheduler in nexus-backend. Each job: **cron (in its
own timezone) → target → only `{alert: true}` produces a message**, the
heartbeat pattern from [`HEARTBEAT.md`](HEARTBEAT.md), for any job.

Code: `nexus-backend/app/scheduler.py`. Jobs: `config/schedule.yaml`.

## Job definition

```yaml
jobs:
  - name: family-digest             # unique
    cron: "0 7 * * *"               # 5 fields, evaluated in tz (DST-correct)
    tz: America/Los_Angeles         # default UTC
    target: {type: internal, name: family.heartbeat}
    timeout_s: 60                   # default 60
    enabled: true                   # default true
```

| `target.type` | Fields | Calls |
|---|---|---|
| `internal` | `name`: `family.heartbeat` | a function in nexus-backend |
| `http` | `url`, `method` (default POST), `token_env` (optional) | any endpoint returning `{alert, text}`, e.g. a standalone app's report ([`APP-INTEGRATION-GUIDE.md`](APP-INTEGRATION-GUIDE.md) §5) |
| `app_report` | `app`, `report` | *H2: resolved from the app's manifest* |

For `token_env`, the variable must exist **inside the container**. Add a line like
`- TRADEWATCH_APP_TOKEN=${TRADEWATCH_APP_TOKEN:-}` to the `nexus-backend`
`environment:` block in `docker/docker-compose.yml`, and set it in `.env`.
Apps on the host are reachable at `http://host.docker.internal:<port>`
(compose maps it via `extra_hosts`).

## Behaviour

- **Misfire = skip.** Runs missed while the backend was down are not
  replayed. After an outage a due job runs once, then resumes its schedule.
- **No overlap.** A job still running at its next due time skips that run (`skipped_overlap`).
- **Failure notices.** The first failure sends one ⚠️ message, recovery sends one ✅. Failures in between are only logged.
- **Malformed reports** (no `alert` bool, or `alert: true` with empty text) count as failures, never as messages.
- **Bad job definitions** are logged at startup and skipped; other jobs still run.

## Delivery

Messages go to `TELEGRAM_OWNER_ID` via Telegram `sendMessage` using
`TELEGRAM_BOT_TOKEN`. If either is unset, alerts go to the backend log instead.

**While n8n still receives Telegram messages:** setting `TELEGRAM_BOT_TOKEN`
alone would also start the native gateway, which deletes n8n's webhook. To
let the scheduler *send* without taking over *receiving*, set both:

```bash
TELEGRAM_BOT_TOKEN=<from @BotFather>
TELEGRAM_GATEWAY_ENABLED=false
```

(`sendMessage` doesn't compete with a webhook; only `getUpdates`/`deleteWebhook` do.)

| Env var | Default | |
|---|---|---|
| `SCHEDULER_ENABLED` | `true` | `false` turns the scheduler off entirely |
| `SCHEDULE_FILE` | `config/schedule.yaml` (compose: `/app/config/schedule.yaml`, mounted read-only from `../config`) | missing file = no jobs |
| `TELEGRAM_GATEWAY_ENABLED` | `true` | see above |

## Operate

```bash
# after editing config/schedule.yaml
docker compose restart nexus-backend
docker compose logs nexus-backend | grep scheduler      # "tradewatch-daily → next 2026-12-28T21:30:00+00:00"

curl -s localhost:8000/scheduler/jobs | python3 -m json.tool   # next run, last status/error per job
curl -s -X POST localhost:8000/scheduler/jobs/tradewatch-daily/run # run now, return the new state
```

## Current jobs vs n8n

`tradewatch-daily` is **enabled** (weekdays 13:30 PT). `family-digest`
ships **disabled** for when n8n's `family-heartbeat` workflow runs the same
digest; enabling both would double it. (The stock agent and its
`stock-movers` job were retired 2026-12-27.) Moving one over is
optional (n8n stays until it has to go):

1. Unpublish the n8n workflow.
2. Set `enabled: true` for the matching job, configure delivery as above, then restart.
3. Check with `POST /scheduler/jobs/<name>/run`.

Rollback: set `enabled: false`, then re-publish the n8n workflow.

## Not yet (later in H1/H2)

- Jobs stored in Postgres plus chat commands (`/jobs`, pause/resume); run history in a `job_runs` table (today it's in memory and the log)
- `app_report` targets from manifests (H2)
