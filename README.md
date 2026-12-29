# Nexus — A Personal Multi-Agent System on Telegram

Nexus is a self-hosted, mobile-first personal automation system. One Telegram bot
routes messages to small, purpose-built agents that track different parts of
life — family/household logistics built in, and standalone apps (first:
Trade Watch, for stocks) connected by manifest. Designed to expand into
task tracking, news curation and project progress; long-term direction in
[`docs/LONG-TERM-ROADMAP.md`](docs/LONG-TERM-ROADMAP.md).

Runs on a home mini PC (FastAPI backend + Postgres, Docker Compose),
reachable from anywhere via Tailscale, with a local LLM doing lightweight
routing and extraction. The backend receives Telegram itself (native
gateway); n8n remains only for the Google Calendar/Gmail imports.

> This repo doubles as a build log. If you're setting up something similar,
> the [`docs/JOURNAL.md`](docs/JOURNAL.md) walks through what actually broke
> and how it got fixed — most of it wasn't in the docs.

---

## Architecture

```
                     ┌─────────────┐
    Telegram (you)   │             │
    ───────────────► │  Telegram   │
    ◄─────────────── │     Bot     │
                     └──────┬──────┘
                            │ webhook (public HTTPS via Tailscale Funnel)
                            ▼
                  ┌───────────────────┐
                  │   n8n (mini PC)   │  ← orchestrator
                  │  - Telegram node  │
                  │  - LLM classify   │
                  │  - Switch/router  │
                  │  - Postgres state │
                  └─────────┬─────────┘
                            │
              ┌─────────────┼─────────────────┐
              ▼             ▼                 ▼
      ┌──────────────┐ ┌──────────┐   ┌───────────────┐
      │ LLM (classify│ │ Postgres │   │ External APIs │
      │ /summarize)  │ │ (state)  │   │ (stock, news) │
      │ local Ollama │ └──────────┘   └───────────────┘
      │  or Claude   │
      │  API         │
      └──────────────┘
```

**Design principle:** n8n is a thin, disposable trigger/routing layer.
Real logic lives in small, swappable pieces (LLM prompts, SQL, HTTP calls) so
the orchestrator itself can be replaced later (e.g. with a custom Python
service) without rewriting the agent logic.

---

## What's built so far

- [x] Telegram bot ⟷ n8n round trip (echo test)
- [x] n8n reachable publicly via Tailscale Funnel (for Telegram webhooks)
- [x] LLM-based intent classification (local Ollama model, JSON output)
- [x] Stock agent — `check` command (Alpha Vantage price lookup)
- [x] Stock agent — `add` / `remove` / `list` (Postgres-backed watchlist)
- [x] Stock agent logic migrated to a Python (FastAPI) backend; n8n is now
      a 3-node thin layer (Trigger → HTTP Request → Reply). See `nexus-backend/`
- [x] Stock agent — scheduled/proactive alerts (heartbeat, M2).
      **Retired 2026-12-27**: stocks moved to the standalone Trade Watch app
- [x] Native Telegram gateway: the backend receives Telegram directly (owner only)
- [x] Home/family agent (events, to-dos, Calendar/Gmail import)
- [x] Generic scheduler (H1, [`docs/SCHEDULER.md`](docs/SCHEDULER.md))
- [x] App hub (H2): standalone apps connect by manifest, with routing, slash
      commands, buttons and `POST /notify`. See [`docs/APPS.md`](docs/APPS.md)
      and [`docs/APP-INTEGRATION-GUIDE.md`](docs/APP-INTEGRATION-GUIDE.md)
- [ ] General task/goal tracking agent
- [ ] News curation agent
- [ ] Home project tracker (+ optional Claude Code headless integration
      for software-type projects)

See [`docs/MILESTONES.md`](docs/MILESTONES.md) for the fuller roadmap.

---

## Repo structure

```
nexus/
├── README.md                          this file
├── .env.example                       template for secrets — copy to .env
├── .gitignore
├── nexus-backend/                     FastAPI service — agent logic migrated out of n8n (Milestone 1)
├── docker/
│   ├── docker-compose.yml             DEFAULT setup: n8n + Postgres + nexus-backend
│   └── optional-ollama-tailscale/
│       ├── docker-compose.ollama-local.yml       Ollama on same host, no Tailscale
│       └── docker-compose.ollama-tailscale.yml   Ollama as Tailscale sidecar (separate host)
├── sql/
│   └── init.sql                       agent + hub tables (idempotent)
├── workflows/
│   ├── agent-slim.json                Telegram → POST /handle → reply (unpublished; rollback only)
│   ├── family-heartbeat.json          Cron → family heartbeat → morning digest if any
│   ├── family-calendar-import.json    Cron → Google Calendar → /agents/family/import
│   └── family-gmail-import.json       Cron → Gmail → extract → Telegram confirm prompt
└── docs/
    ├── JOURNAL.md                     what we actually hit building this, in order
    ├── MILESTONES.md                  roadmap / checklist
    ├── SETUP.md                       clean step-by-step setup from zero
    ├── EXPORTING.md                   how to export/version your n8n workflows
    ├── BACKEND-CUTOVER.md             swapping n8n over to nexus-backend
    ├── HEARTBEAT.md                   the scheduled-but-silent alert pattern
    └── IMPORT.md                      external import: GCal sync + Gmail confirm loop
```

---

## Quick start

See [`docs/SETUP.md`](docs/SETUP.md) for the full walkthrough. Short version:

```bash
# 1. Network mesh (once, on every device you want connected)
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up

# 2. Clone this repo on your orchestrator host (e.g. a mini PC)
git clone <your-repo-url> nexus
cd nexus/docker

# 3. Configure secrets
cp ../.env.example .env
# edit .env with your actual values

# 4. Bring up n8n + Postgres
docker compose up -d

# 5. Make it reachable on your tailnet (no public URL needed since the
#    hub long-polls Telegram; Funnel was turned off 2026-12-28)
sudo tailscale serve --bg --https=5678 http://127.0.0.1:5678

# 6. Open the editor
open https://<your-tailnet-hostname>.ts.net:5678
```

Then follow `docs/SETUP.md` from the "Build the Telegram bot" section onward.

---

## Local LLM vs Claude API — why both exist here

Not every task needs a frontier model. This project deliberately splits work:

| Task | Model | Why |
|---|---|---|
| Classify a short command into JSON (`check AAPL` → `{action, ticker}`) | Local (Ollama) | Cheap, frequent, low-stakes, doesn't need deep reasoning |
| Summarize/reason over ambiguous input (parsing an unstructured email, scoring news relevance) | Claude API | Needs actual judgment; local small models are noticeably less reliable at this |

The `docker/optional-ollama-tailscale/` configs are there if you want to run
your own local model server on separate hardware. The default compose file
assumes you already have *some* LLM endpoint reachable (local or cloud) and
just wires n8n to call it — swap the URL/credentials in the workflow's HTTP
Request node.

---

## Cost reality check

For personal-scale usage (a handful of commands a day across 5 agents), Claude
API costs a few dollars a month — not worth over-engineering a local-only
setup purely to save money. Use local models where you want zero cloud
dependency or are already running the hardware for other reasons (e.g. edge
AI development), not as the default cost-optimization move.

---

## License

MIT — do whatever you want with this.
