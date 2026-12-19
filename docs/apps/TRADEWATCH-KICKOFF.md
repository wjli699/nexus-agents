# Trade Watch — Kickoff (start a new repo and session)

Trade Watch is built in **its own repo**, in its own Claude Code sessions,
not inside nexus-agents. This page covers setup and the first prompt.

## 1. Create the repo (once)

**From the MacBook Pro** (recommended for T0, since you can run it locally right away):

```bash
cd ~/work/repo
gh auth switch -u wjli699          # gh holds several accounts; make sure this one is active
gh repo create wjli699/tradewatch --private --add-readme
# Clone over HTTPS, not gh's default SSH: the SSH key on this Mac belongs to
# atriva-ai and is denied. The -c flags persist into the repo, so push works too.
git clone -c credential.helper= -c 'credential.helper=!gh auth git-credential' \
  https://github.com/wjli699/tradewatch.git
cd tradewatch
mkdir -p docs
curl -fsSL -H "Authorization: token $(gh auth token)" \
  https://raw.githubusercontent.com/wjli699/nexus-agents/main/docs/APP-INTEGRATION-GUIDE.md -o docs/APP-INTEGRATION-GUIDE.md
curl -fsSL -H "Authorization: token $(gh auth token)" \
  https://raw.githubusercontent.com/wjli699/nexus-agents/main/docs/apps/TRADEWATCH-PLAN.md -o docs/PLAN.md
git add docs && git commit -m "docs: integration guide and plan from nexus-agents" && git push
claude
```

A separate folder gives the app its own Claude Code project: separate
session history, memory and `CLAUDE.md`. Nexus context won't leak into it,
and the other way round.

**From your phone:**

- **Cloud session:** the repo must exist on GitHub first, so run the commands
  above once from any machine. Then in the Claude app → **Code** → pick
  `wjli699/tradewatch` → start a session. It runs in a cloud sandbox: good
  for writing code and running tests, but it **can't reach your tailnet**
  (mini PC, Postgres, local LLM).
- **Remote Control:** start `claude` in `~/work/repo/tradewatch` on the
  MacBook, run `/remote-control`, then continue from your phone. The code runs on your Mac,
  with full local access. The Mac has to stay awake.

## 2. First prompt (paste into the new session)

```
This is Trade Watch, a standalone web app. Read docs/PLAN.md and
docs/APP-INTEGRATION-GUIDE.md first. They are the spec.

Do milestone T0 only:
- Python 3.12 FastAPI app, pydantic-settings config, SQLite (WAL), Dockerfile,
  .env.example, pytest
- GET /health and GET /nexus/manifest (schema_version 0.1, empty commands)
- Bearer-token check on /api/* (APP_TOKEN), UI shell with Jinja2 + HTMX
  (layout + nav: Dashboard, Watchlist, Suggestions, Rules, Replay)
- Notifier interface with LogNotifier (NexusNotifier comes in T5)
- Copy the contract test from the guide (section 10) into tests/
- Write a CLAUDE.md for this repo: what the app is, the hub/app contract,
  "suggestions only, never place orders", conventional commits

Then stop, and list the decisions needed for T1-T2 (data provider,
portfolio source, how I hand over algorithms).
```

## 3. What to reuse from nexus-agents

Kept small on purpose: the app is standalone, so you copy patterns, not shared code.

| Take | From | Use in Trade Watch |
|---|---|---|
| The spec | `docs/APP-INTEGRATION-GUIDE.md`, `docs/apps/TRADEWATCH-PLAN.md` | `docs/` (step 1 copies them) |
| Config pattern | `nexus-backend/app/config.py` | pydantic-settings, env-driven |
| Container | `nexus-backend/Dockerfile` | same slim image; keep `tzdata` in requirements |
| Quote client | `nexus-backend/app/market.py` | fine for T1 portfolio prices (delayed/EOD). **Not** for real-time signals |
| Move parsing and alert phrasing | `nexus-backend/app/agents/stock.py` (`_parse_pct`, `_format_movers`, `_when`) | daily summary text |
| Test style | `nexus-backend/tests/` (TestClient, monkeypatched externals) | same approach |
| LLM JSON helper | `nexus-backend/app/llm.py` (`complete_json`) | only for T6's optional explanations |
| Your watchlist tickers | `SELECT ticker FROM watchlist` on the Nexus Postgres | seed the first rules |
| Portfolio orchestrator | `reference/portfolio-orchestrator/` (gitignored, on the Mac) | T1 portfolio logic (`calc.py`, `ops.py`) if you fold it in |

**Don't take:** `db.py` (asyncpg/Postgres; Trade Watch uses SQLite),
`telegram.py`, `router.py`, `dispatch.py`. Channels and routing are the hub's
job. Don't call Telegram directly from the app; use Nexus `/notify` (T5).

## 4. Until the hub is ready

- T0–T4 don't need Nexus at all. Run with `NEXUS_URL` unset (`LogNotifier`).
- Hub milestone **H1** (generic scheduler) can already call a report URL on a
  schedule (`target: {type: http, ...}` in `config/schedule.yaml`). H2 adds
  manifest-based commands, buttons and `/notify`.
