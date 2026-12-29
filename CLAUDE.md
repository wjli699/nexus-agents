# CLAUDE.md — Project Context for Claude Code

This file is read automatically by Claude Code at the start of every
session in this repo. It exists so you don't have to re-explain project
history — everything below is the condensed context from the planning
conversation that led to this codebase.

## What this project is

`nexus-agents` — a self-hosted, mobile-first personal multi-agent system.
One Telegram bot routes messages to small, purpose-built agents that track
different parts of life. Currently: a built-in family/household agent, and
standalone apps connected by manifest (first: Trade Watch, which replaced
the old stock agent on 2026-12-27).

Full architecture rationale, roadmap, and API spec are in this repo:
- `README.md` — architecture overview, what's built
- `docs/JOURNAL.md` — every infra gotcha hit so far (Tailscale DNS, n8n
  quirks, Docker networking) — check here before re-debugging something
  that was already solved
- `docs/MILESTONES.md` — phased roadmap
- `ROADMAP.md` — GitHub Milestone/Issue-formatted version of the roadmap
- `api-spec-v0.1.md` — the Python backend API endpoints being migrated to
- `docs/LONG-TERM-ROADMAP.md` — long-term direction (app platform, coding
  agent, desktop/mobile clients; tracks N1–N7 in `ROADMAP.md`)

## Current state (as of this handoff)

- Infra: Tailscale mesh (mini PC `atriva-svc` + MacBooks + a relay-based
  Ollama server, `qwen3.5:9b`). Docker Compose on the mini PC: nexus-backend,
  Postgres, n8n. Trade Watch runs in its own compose project, joined to
  the hub's network.
- nexus-backend owns Telegram (native gateway, owner only, since
  2026-12-19), routing, the generic scheduler (H1) and the app hub (H2:
  manifests, slash commands, buttons, `/notify`).
- Built-in agent: family (events, tasks, Calendar/Gmail import). The stock
  agent was retired 2026-12-27; Trade Watch (separate repo) covers stocks.
- n8n is left only for the Google Calendar and Gmail import crons (M4.6
  moves them). Deploy steps and box details: `docs/APPS.md`, `docs/JOURNAL.md`.
- Next: ROADMAP.md (M4.6, then the long-term N tracks).

## Key architectural decisions (don't relitigate these without cause)

1. **n8n stays only as a thin trigger/routing layer.** All real logic
   (prompts, SQL, API calls) belongs in the Python backend, callable via
   simple HTTP endpoints. This was a deliberate choice so migrating off
   n8n later doesn't require rewriting agent logic — reasoning documented
   in `README.md` under "why n8n first."

2. **Local LLM (Ollama) for classification, cloud (Claude API) reserved
   for genuine reasoning tasks** (parsing ambiguous input, news relevance
   scoring). Classification is cheap/frequent/low-stakes — doesn't need a
   frontier model. See README's "Local LLM vs Claude API" section.

3. **Each agent has a small, explicit, fixed command set** — not
   open-ended natural language capability. E.g. the (retired) stock agent only supported
   `check/add/remove/list`. This was a deliberate scope decision, not a
   limitation to "fix" — see the design discussion that led to
   `docs/MILESTONES.md`'s "explicitly out of scope" notes per phase.

4. **Heartbeat pattern borrowed from OpenClaw** (not their codebase, just
   the pattern): a scheduled check that stays silent unless something's
   actually notable, rather than a chatty periodic status message. See
   Milestone 2 in `ROADMAP.md`. Explicitly did **not** adopt OpenClaw's
   Gateway/multi-channel/skill-marketplace architecture — that solves
   problems (20+ channels, device pairing, model failover) this project
   doesn't have. Also explicitly avoided their "tool execution has full
   user permissions" pattern — each agent's action set stays scoped.

5. **LangGraph/multi-step orchestration is intentionally NOT used for the
   core 5 agents** — their logic is simple classify+route+execute, plain
   Python conditionals are sufficient. It's reserved for the separate trip
   planner concept (see Backlog in `ROADMAP.md`), which genuinely needs
   multi-step research + feasibility-checking loops. Don't introduce
   LangGraph/CrewAI into the core agents without a concrete case for why
   plain routing is insufficient.

6. **Postgres for structured state, not vector/embedding search.** Each
   agent's data (watchlist, future task list, etc.) is small and
   explicitly structured — a vector DB would be solving a recall problem
   this project doesn't have.

7. **Read `docs/PORTFOLIO-MERGE.md`** — the plan for porting the portfolio
   orchestrator (`reference/portfolio-orchestrator/`, gitignored) into
   nexus-backend and leaving n8n. Its "Decisions" section has the same status
   as the ones above, except where the owner has since revised it:
   - **No Claude API yet.** Decision 3 (Claude for portfolio parsing) and
     decision 8's `ANTHROPIC_API_KEY` are deferred — portfolio free-text
     parsing uses the same local Ollama as everything else until local
     accuracy proves insufficient. The Confirm gate is what makes this safe.
   - **Host-first app integration.** Decision 2 assumed the tracker moves
     into Docker. Instead, an external app runs on the host (any folder,
     iterated freely) and registers with Nexus so it's reachable over
     Telegram without editing the nexus codebase; moving it into compose is
     a later "graduation" step, once the app has proven useful.
   - **Declarative command manifest, not one bespoke agent per app
     (2026-09-30).** Decision 6's registered-apps config widens from
     supervisor-only metadata (name / base URL / health path / tailnet
     port) to also declare each app's fixed *read* command set — one entry
     per command, `{method, path}`. A single generic adapter in
     nexus-backend dispatches against that manifest, so a brand-new
     read-only app ("what's my gain today," or whatever Claude Desktop
     builds next) answers chat queries with a manifest file next to it, not
     a nexus-backend commit. Writes still need a bespoke per-app
     typed-operation schema and the Confirm gate — decision 4 (fixed,
     explicit command sets, never open-ended tool execution) still applies
     in full; the manifest only collapses the read path. This is meant to
     generalize past portfolio: it's the mechanism for "many small local
     apps," not a portfolio-specific shortcut. See ROADMAP.md M4.5.

8. **Nexus is a hub; new features are standalone apps (2026-12-10).**
   The hub owns channels, routing, a generic scheduler and `/notify`. New
   domain features are standalone web apps built to
   `docs/APP-INTEGRATION-GUIDE.md` and connected by manifest (ROADMAP H1–H2).
   Don't add new domain agents inside nexus-backend, and don't rewrite the
   existing stock/family agents. They retire when a standalone app replaces
   them. First app: `docs/apps/TRADEWATCH-PLAN.md`.

## Known gotchas (see docs/JOURNAL.md for full detail)

- Local reasoning models (Qwen3) put JSON in the `thinking` field unless
  `"think": false` is explicitly passed
- n8n's HTTP Request node needs raw JSON body mode, not "Body Parameters"
  rows, or booleans get sent as strings
- Postgres `DELETE ... RETURNING` + n8n's "Always Output Data" setting
  interact: check for the actual returned field, not just item count,
  or you get "Removed undefined" on a no-op delete

## What to do first in a new session

1. Read `ROADMAP.md`, find the next unchecked item under the current
   Milestone
2. Check `docs/JOURNAL.md` if you hit an infra issue — it may already be
   solved there
3. Cross-reference `api-spec-v0.1.md` before writing any new endpoint —
   the shape of each endpoint (request/response format) is already decided
