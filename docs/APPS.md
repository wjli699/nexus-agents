# Apps: operating the hub side (ROADMAP H2)

How a standalone app built to `docs/APP-INTEGRATION-GUIDE.md` (contract
v0.1) is connected, used and debugged. Nothing here is app-specific.

## Connect an app

1. Put the app on the hub's Docker network (`docker_default`, JOURNAL #14),
   or run it on the host and use `http://host.docker.internal:<port>`.
2. Add it to `config/apps.yaml`: `name`, `base_url`, `token_env`, `notify_token_env`.
3. Put both tokens in `docker/.env` and pass them through in
   `docker/docker-compose.yml` (`nexus-backend.environment`):
   - `<APP>_APP_TOKEN`: the app's own `APP_TOKEN`. The hub sends it as `Authorization: Bearer`
     on every app call.
   - `<APP>_NOTIFY_TOKEN`: generate it with `openssl rand -hex 32`. The app sends it on
     `POST /notify` (its `NEXUS_NOTIFY_TOKEN`).
4. `docker compose up -d nexus-backend` (env changes need a recreate), then
   `/status` in Telegram or `curl -s localhost:8000/apps`.

Manifest changes (new commands, a new report) need no hub restart: `/reload`
in chat or `curl -X POST localhost:8000/apps/reload`. An app that was down
when the hub started is retried automatically, at most once a minute, when a message arrives.

## What the user gets

| Input | What happens |
|---|---|
| plain words | Router stage 1 picks a built-in agent or an app (manifest `description` + `router_examples`). Stage 2 picks a visible command and raw args. Args are then typed: tickers upper-cased, `date` resolved by `app/dates.py`. Two LLM calls, about 6 s |
| `/<command> [args]` | Runs that command on whichever app declares it, with no LLM call. Positional args fill in declared order, and the last one takes the rest of the line. `key=value` also works |
| `/<app>:<command>` | Same, when two apps declare the same command name |
| `/t`, `/q`, `/port`, `/perf`, `/mov`, `/sig`, `/sug` | `slash_aliases` in `config/apps.yaml` |
| `/<word>` (no args, not a command or alias) | `slash_fallback` in `config/apps.yaml` runs that command with the word as its argument: `/tsla` = `/ticker tsla`. A word that isn't a valid argument gets "Unknown command". A ticker that collides with a shortcut (e.g. `T`) needs `/t t` |
| `/help` | Every app's visible commands |
| `/status` | Each app's `/health`: version, status, `issues`, manifest errors. Also scheduler failures |
| `/reload` | Re-reads `apps.yaml` and refetches every manifest |

Hidden commands are never offered to the router or to slash commands. They
run only from a button the same app sent.

A `confirm: true` command first makes a dry-run call (`X-Nexus-Dry-Run: 1`)
and shows the preview with Confirm and Cancel. Confirm repeats the call with
an `Idempotency-Key`. These buttons are single-use and expire after 10 minutes.

## Buttons

`callback_data` is just `b:<id>`. The stored action (app, command, args)
lives in `hub_button_actions`. On a tap the hub checks that the same app
still declares the command, re-types the args strictly, calls the app, and
edits the message to show the result. Command buttons last 7 days.

**Taps need the native gateway** (ROADMAP M4 cutover, live since 2026-12-19). n8n's
Telegram Trigger only took messages. `/handle` still returns text only.

## Push: `POST /notify`

| Response | When |
|---|---|
| 202 `{"status":"accepted"}` | Sent. `dropped_buttons: n` if some buttons weren't valid |
| 202 `{"status":"duplicate"}` | Same `dedup_key` already sent in the last 24 h |
| 401 | Unknown app, the app has no `notify_token_env`, or the token is wrong |
| 422 | Malformed body: empty text, text over 4000 characters, or an unknown priority |
| 429 | 30 notifications sent in the last hour by this app |
| 502 | Telegram refused or was unreachable. Not deduped, so the app can retry |

Every request writes one row to `hub_notifications`: status, priority, text
length and button count, never the text itself. `priority` is recorded, and
both levels are sent immediately for now.

Delivery uses `TELEGRAM_BOT_TOKEN` plus `TELEGRAM_OWNER_ID`. Without them,
messages only go to the backend log. Sending doesn't compete with n8n's webhook, so set
both with `TELEGRAM_GATEWAY_ENABLED=false` while n8n still receives (docs/SCHEDULER.md).

```bash
curl -s localhost:8000/apps | python3 -m json.tool
docker compose exec -T postgres psql -U nexus -d nexus -c \
  "SELECT created_at, app, status, priority, dedup_key FROM hub_notifications ORDER BY id DESC LIMIT 20"
```

## Scheduled reports

```yaml
- name: tradewatch-daily
  cron: "30 13 * * 1-5"
  tz: America/Los_Angeles
  target: {type: app_report, app: tradewatch, report: daily_summary}
```

The report is resolved from the manifest at run time. A report the app
doesn't declare is a job error, and the scheduler sends one failure notice.

## Schema

The tables are in `sql/init.sql` (idempotent). On an existing database:

```bash
cd docker && docker compose exec -T postgres psql -U nexus -d nexus < ../sql/init.sql
```
