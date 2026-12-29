# nexus-backend

FastAPI service that holds the agent logic being migrated out of n8n nodes
(ROADMAP.md Milestone 1). n8n shrinks to Trigger → HTTP Request → Reply and
calls the endpoints here.

Endpoint shapes are fixed in [`../api-spec-v0.1.md`](../api-spec-v0.1.md) —
check it before adding a route.

## Current state

`POST /handle` — **what n8n calls.** Runs the top-level router, dispatches
to the chosen agent's `handle()`, returns `{text}`. n8n stays one HTTP call.

`POST /router/classify` — just the routing step (`family` | a registered
app | `unknown`), exposed for debugging. Local Ollama, one call.

Registered apps (Trade Watch, ...) are reached through the generic app hub:
`docs/APPS.md`.

`POST /agents/family/handle` — family hub: sub-classifies `event` vs
`task`, then events `add`/`list`/`remove`/`next` (table `family_events`) or
tasks via the shared `app/tasks.py` (`domain='family'`). Manual entry only
in M3; calendar/email import is M3.5. Recurring events (yearly birthdays
etc.) roll their next occurrence forward.

Dates: the local model extracts the date *phrase* verbatim
(`"by friday"`, `"end of next week"`); `app/dates.py` resolves it
deterministically. Local models get weekday math wrong, so it never does
the arithmetic. Unresolvable phrase → the agent asks for `YYYY-MM-DD`.

The stock agent (`/agents/stock/*`, M1–M2) was retired on 2026-12-27; the
standalone Trade Watch app replaces it. Its old `watchlist` table is left
in existing databases, unused.

## Layout

```
app/
├── main.py            FastAPI app + lifespan (DB pool) + /health
├── config.py          env-var settings (mirrors compose Postgres vars)
├── db.py              asyncpg pool lifecycle
├── llm.py             Ollama JSON call + defensive parse (shared by classifiers)
├── router.py          stage 1 (agent or app) + stage 2 (app command + args)
├── dispatch.py        message → Reply; slash.py, adapter.py, buttons.py for apps
├── telegram.py        native gateway; notify.py outbound + /notify log
├── scheduler.py       generic scheduler (H1)
├── agents/
│   └── family.py      events + tasks
└── routers/           HTTP surface: root (/handle), family, apps, scheduler
tests/                 LLM and HTTP stubbed, no network
```

## Run locally

```bash
cd nexus-backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# point at a reachable Postgres + LLM (defaults assume the compose network)
export POSTGRES_HOST=localhost POSTGRES_PASSWORD=... LLM_BASE_URL=http://...
uvicorn app.main:app --reload --port 8000
```

Or via Docker Compose (from `docker/`): `docker compose up -d nexus-backend`.
Inside that network other services reach it at `http://nexus-backend:8000`.

## Tests

```bash
pip install pytest
python -m pytest
```
