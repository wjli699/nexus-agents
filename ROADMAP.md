# Roadmap — GitHub Project Plan

Format: each `##` is a Milestone (create as a GitHub Milestone), each `- [ ]`
under it is an Issue (create as a GitHub Issue, assign to that Milestone).
Suggested Project board columns: **Backlog → In Progress → Done**.

---

## 🎯 True North: Alpha-Ready Release

**Alpha means: a stranger clones the repo, runs one setup step, connects
Telegram, and has working stock + calendar/task tracking within a few
minutes — no n8n UI, no Google Cloud Console, no live debugging help
required.** Milestones 4-8 below exist to make that sentence true. M9+
(Project agent, News agent, everything in Backlog) are explicitly
post-alpha — do not pull from them until the true north above is met.

**One deliberate exception (2026-09-29): M4.5, the portfolio agent.**
*(Superseded 2026-12-27: the portfolio lives in Trade Watch and the
registry became H2; see M4.5.)* It is
owner-only work that does not advance the true north, and it is scheduled
before the alpha packaging milestones anyway — the owner's call, made
knowingly. The reasons it is worth the delay: it retires a second always-on
service (a Mac launchd bot that goes silent whenever the laptop sleeps), and
the host-app registration it introduces is reusable infrastructure rather
than one agent's plumbing. Its *tracker* stays personal — real holdings,
an unofficial Yahoo quote endpoint — and is not part of the alpha's
advertised feature set. See `docs/PORTFOLIO-MERGE.md`.

Why this reprioritization (2026-09-11): M3.5 shipped a real,
differentiated feature (Gmail extraction + confirm loop) but getting it
working live surfaced how much of the *setup* friction lives in n8n
itself (OAuth-screen UI drift, stale credential caching, node
field-name/version inconsistency, reverse-proxy header quirks) — none of
which is a Python backend bug (109 tests, zero issues found there beyond
things we could and did unit-test). That's a packaging problem, not a
feature gap, and it's the difference between an alpha someone finishes
setting up and one they abandon in the first 15 minutes.

**Positioning, not just setup ease:** the durable differentiator against
both OpenClaw-style general agents and hosted no-code agent builders
(Zapier, Lindy, etc.) isn't "easier to install" — that's a race we can't
win against companies with a hosted product. It's that every agent has a
**fixed, explicit command set**, never open-ended autonomous tool
execution (`CLAUDE.md` decisions 3 and 4's "avoided their 'tool execution
has full user permissions' pattern"). Lead the alpha's messaging with
that, not with ease-of-setup alone.

**Architecture direction (owner decision, 2026-12-10): Nexus is a hub, and
apps are standalone.** Nexus owns channels (Telegram, later desktop), the
LLM router, a **generic scheduler** and push (`/notify`). Domain features
are built as **standalone web apps**, each with its own UI, data and
milestones, and connected through a declared manifest:
[`docs/APP-INTEGRATION-GUIDE.md`](docs/APP-INTEGRATION-GUIDE.md). The
existing in-hub stock and family agents stay as they are and retire only when a
standalone app replaces them; no rewrite now. First standalone app:
[`docs/apps/TRADEWATCH-PLAN.md`](docs/apps/TRADEWATCH-PLAN.md) (separate
repo, milestones T0–T7). Hub work is **H1–H2** below. This extends M4.5's
host-app registration from read-only commands to reads, writes, reports and push.

**Long-term direction (owner, 2026-12-20): a personal app platform.** The
hub also runs small apps on the PC, a coding agent builds one-page apps from
a template, and desktop and mobile clients pair with the hub to use, build
and manage them. All data stays in a PC folder in open formats. Complex apps
(Trade Watch) still connect through the manifest. Plan:
[`docs/LONG-TERM-ROADMAP.md`](docs/LONG-TERM-ROADMAP.md); tracks **N1–N7**
below. Whether this replaces the alpha true north above is an open owner
decision (that doc, §7).

**Explicitly out of scope for alpha** (don't let these creep back in):
Project agent, News agent, multi-user/family-shared permissions, trip
planner, packaged Windows/Mac installer, a hosted/managed offering. All
real, all Backlog or M9+, none of them block the true north above.

---

## Milestone 1: Python Backend Migration (Stock Agent) — DONE (agent retired 2026-12-27)
Goal: move existing working n8n logic into a real, testable Python service.
No new functionality — this is a straight port, verified against current
n8n behavior at each step.

- [x] Scaffold FastAPI project (`nexus-backend/`), Dockerfile, add to
      docker-compose alongside n8n/Postgres
- [x] Implement `/agents/stock/handle` (combined endpoint — classify +
      route + execute, see api-spec-v0.1.md)
- [x] Port classify prompt from n8n's HTTP Request node
- [x] Port `check` logic (Alpha Vantage call + formatting)
- [x] Port `add` logic (Postgres INSERT, UPPER() normalization)
- [x] Port `remove` logic (Postgres DELETE...RETURNING, the
      optional-chaining fix for "wasn't on your watchlist")
- [x] Port `list` logic (Postgres SELECT + empty-list handling)
- [x] Simplify n8n workflow to 3 nodes: Trigger → HTTP Request → Reply
      (`workflows/stock-agent-slim.json`; steps in `docs/BACKEND-CUTOVER.md`)
- [x] Side-by-side test: `scripts/parity_check.py` (11 cases) + full
      command set re-run end-to-end through Telegram against the backend
- [x] Decommission old n8n branches — done wholesale: the n8n_data volume
      was wiped during setup, so the old fat workflow (Switch, per-branch
      Postgres nodes, etc.) is gone. Only the slim workflow was re-imported.

Notes:
- Bound params (`$1`) replace n8n's `UPPER('...')` string interpolation.
- Unrecognised messages / missing tickers return usage text; the old n8n
  Switch defaulted to `check` and threw on a null ticker.
- Date resolution is deterministic (`app/dates.py`), not LLM. The local
  model only extracts the date *phrase* verbatim; Python resolves it. The
  M3 accuracy probe showed qwen3.5 gets weekday math wrong ("by friday" →
  Saturday); phrase-extract + deterministic-resolve scored 11/11.

## Milestone 2: Heartbeat Pattern (borrowed from OpenClaw)
Goal: proactive alerts, not just reactive commands.

- [x] Implement `/agents/stock/heartbeat` endpoint — deterministic
      threshold check (>= `HEARTBEAT_MOVE_THRESHOLD_PCT`, default 5%) across
      watchlist; no LLM. Returns `{alert:false}` or `{alert:true, text}`.
- [x] Add n8n Cron trigger → call heartbeat endpoint → only send Telegram
      message if `alert: true` (`workflows/stock-heartbeat.json`; default
      is one midday run/weekday — Alpha Vantage free tier is 25 req/day and
      each run is one request per ticker, see `docs/HEARTBEAT.md`)
- [x] ~~Verify "quiet on a normal day" behavior~~ **Superseded 2026-12-27:** the stock agent
      and its heartbeat were retired; Trade Watch's `daily_summary` is quiet on a quiet day
- [x] Document the pattern as reusable for future agents — `docs/HEARTBEAT.md`
      (linked from README)

> **Roadmap restructured (2026-09-01) after the M3 planning discussion.**
> Two kinds of "task" fell out of it:
> - **Task** = a small action item that always belongs to a domain
>   ("research NVDA earnings" → stock; "book dentist" → family). Just
>   `done: yes/no` + optional due date. NOT its own agent — a shared
>   capability every agent embeds, backed by one `tasks` table with a
>   `domain` column and an optional `project_id`.
> - **Project** = a big, named, multi-step effort with its own priority,
>   cadence, and progress log (job interview, kitchen remodel). Its own
>   agent (was "Home Project Tracker", now generalized).
>
> So: old M4 "Task agent" is **dissolved**; old M5 "Home Project Tracker"
> becomes the **Project agent** and moves up to M4. Decisions locked:
> M3 is manual-entry only (import is M3.5); Google Calendar sync is
> **read-only** (GCal stays source of truth); **local Ollama for all
> classification/parsing for now** — revisit Claude API only if relative-date
> parsing ("next Friday") proves unreliable in practice.

## Milestone 3: Family / Household Agent + shared task capability — DONE
Goal: second agent (proves the router pattern with 2+ agents), and a
central hub for family events + family to-dos. Manual entry only.

- [x] Design schema: `family_events` (calendar shape) + shared `tasks`
      table (`domain`, `title`, `status`, `due_date?`, `notes`,
      `project_id?`) — added to `sql/init.sql`
- [x] Implement `/router/classify` — top-level agent dispatch (stock |
      family), local Ollama, called by n8n before the per-agent endpoint.
      Router picks the agent only; each `/handle` sub-classifies.
- [x] Shared `app/tasks.py` — `add` / `list` / `done` / `remove`, scoped
      by `domain`; each agent delegates its task subcommands here
- [x] Implement `/agents/family/handle` — sub-classify `event` vs `task`,
      then: events `add` / `list` / `remove` / `next`; tasks via `tasks.py`.
      Also `POST /handle` (top-level): router.classify → dispatch → reply,
      so n8n is one call.
- [x] `/agents/family/heartbeat` — morning digest: events through
      today+`FAMILY_DIGEST_LOOKAHEAD_DAYS` + tasks due/overdue. Quiet if
      nothing. Deterministic.
- [x] n8n workflows: `agent-slim.json` (Trigger → POST /handle → reply —
      routing is server-side now, so n8n stays one call) + `family-
      heartbeat.json` (Cron → digest). Stock command workflow re-pointed
      from `/agents/stock/handle` to `/handle`.

## Milestone 3.5: Calendar & email import (family) — DONE
- [x] `/agents/family/import` — accept normalized items, dedupe/upsert by
      (`source`, `external_id`)
- [x] n8n Google Calendar node (OAuth) → scheduled pull of upcoming events
      → POST to import endpoint (read-only; GCal is source of truth)
- [x] n8n Gmail node → filter household senders → local-LLM extract
      candidate events → Telegram "add this? y/n" confirm loop → import

## Milestone 3.9: Security fixes — DONE
Found while reviewing the repo for the portfolio merge; done ahead of
everything else because both were live exposures, not future risks.

- [x] The bot answered anyone: `/handle` now requires `TELEGRAM_OWNER_ID`
      to match the sender, and `agent-slim.json` passes `message.from.id`.
      A missing `user_id` fails closed; rejections log the sender id but
      never the message text
- [x] `8000:8000` and `5678:5678` published the unauthenticated backend and
      the whole n8n editor to the LAN — both now bind `127.0.0.1` only
- [x] Funnel exposed the n8n editor publicly — **Done 2026-12-28:** Funnel
      off; `/` is tailnet-only `tailscale serve` (see JOURNAL #15)

## Milestone 4: Leave n8n, part 1 — native gateway
Goal: eliminate n8n as a dependency entirely. Every real bug this whole
project has had lived in the Python backend and got caught by tests;
every hour of live-debugging pain in M3.5 was n8n's UI/version drift.
`CLAUDE.md` decision 1 already anticipated this — "migrating off n8n
later doesn't require rewriting agent logic" — this is that migration,
not a reversal. Split into parts 1 (this) and 2 (M4.6) so the system
keeps working throughout: Google imports stay in n8n until M4.6.

Port ideas from `reference/portfolio-orchestrator/orch/{bot,telegram}.py`,
switching `urllib` for `httpx` and threads for asyncio.

- [x] `app/telegram.py` — async long-polling task started from FastAPI
      `lifespan`; owner allowlist (private chats only, log-and-ignore
      everyone else), command + callback registry, HTML send/edit helpers.
      Calls the existing `/handle` logic in-process (extracted into
      `app/dispatch.py`, shared with the `/handle` route itself). Gated on
      `TELEGRAM_BOT_TOKEN` being set — n8n stays the trigger layer until the
      cutover below is done by hand
- [x] **Cutover gotcha:** deactivate `agent-slim` in n8n *before* starting
      the poller, and call `deleteWebhook` once — a bot token has exactly
      one consumer, and `getUpdates` returns 409 Conflict while a webhook
      is registered. The heartbeat and Gmail workflows only *send*, so
      they keep working. **Done 2026-12-19:** "Nexus Agent (slim)"
      unpublished, `TELEGRAM_GATEWAY_ENABLED=true`, owner-only (other
      senders are ignored). Gateway sends retry a failed connect (1 s, 3 s)
- [ ] Parity check through the gateway: every family command (and the
      Gmail "confirm N / skip N" replies) works as it did via n8n.
      (`scripts/parity_check.py` was stock-only and was removed with it)
- [x] ~~`app/scheduler.py` in-process scheduler~~ **Superseded 2026-12-27:** done as H1
- [ ] Decommission `workflows/agent-slim.json` (unpublished; kept as the
      rollback) and `family-heartbeat.json` once the gateway has run cleanly
      for a while. `stock-heartbeat.json` was removed 2026-12-27
- [ ] `app/changes.py` — the shared proposal → Confirm/Cancel → write →
      audit → undo pipeline, ported from `orch/changes.py`. *(2026-12-27:
      apps do their own confirms through the contract, so only the family
      agent would use this. Skip it if family moves to the N7 Events app.)* An `audit_log`
      table in Postgres (add to `sql/init.sql`) replaces JSONL; "before"
      copies go in a JSONB column
- [ ] Keep the semantics exactly: re-check the data fingerprint at confirm
      and rebuild the preview if it changed; previews expire after 10
      minutes; `/undo` restores the before-copy **only if** the current
      fingerprint still equals the recorded after-fingerprint, and
      otherwise refuses and explains why
- [ ] (Optional, later) move the family "confirm N / skip N" flow onto
      buttons now that a button pipeline exists

## Milestone H1: Generic scheduler (replaces the n8n cron triggers)
Goal: one in-process scheduler that runs *any* job, not one per agent.
Pulled forward from M4's `app/scheduler.py` item, generalized.

- [x] `app/scheduler.py`: asyncio, cron expressions, per-job timezone,
      no overlapping runs of the same job, misfire policy (skip runs missed
      while the backend was down; never burst-replay them)
- [x] Job = target + gate + delivery. Targets: an **internal function**
      (`family.heartbeat`; `stock.heartbeat` until 2026-12-27) or an **http** endpoint (any
      app report URL + bearer token). `app_report` (resolved from a manifest)
      comes with H2. The gate is the `{alert, text}` contract
- [x] Jobs in `config/schedule.yaml` (`docs/SCHEDULER.md`)
- [ ] Jobs in a `scheduled_jobs` table plus chat commands (`/jobs`, pause/resume)
- [x] Failing job notifies the owner once, and once on recovery; in-memory
      status at `GET /scheduler/jobs`, manual run at `POST /scheduler/jobs/{name}/run`
- [ ] Persistent run history (`job_runs` table)
- [x] Delivery via Telegram `sendMessage` without taking over the webhook
      (`TELEGRAM_GATEWAY_ENABLED=false`), so the scheduler works while n8n receives
- [ ] (Optional) run the family digest from the shipped, disabled
      `family-digest` job. The stock half is done: `stock-movers` was removed
      with the stock agent, and `tradewatch-daily` is enabled (2026-12-27).
      The calendar import stays in n8n (Google login, see M4.6)
- [x] Tests: cron/timezone edge cases (DST), misfire skip, overlap, gate,
      failure/recovery notices, http target, endpoints (28 tests)

## Milestone H2: App registry, manifest v1, push
Goal: a standalone app built to `docs/APP-INTEGRATION-GUIDE.md` connects
with a config entry, with no nexus-backend commit. Supersedes the narrower
read-only registry items in M4.5 (portfolio becomes one consumer).

- [x] `config/apps.yaml` loader; fetch and validate each app's
      `/nexus/manifest` at startup and on `/reload`; per-app bearer tokens
      (plus lazy retry of a missing manifest, at most once a minute)
- [x] Router: two-stage classification (built-in agents + registered apps
      by description/examples → command + typed args); `date` args resolved
      by `app/dates.py`, never the LLM
- [x] Generic command adapter: build the HTTP call from the manifest, map the
      response `text` / `buttons` / errors to Telegram, 10 s timeout
- [x] Generic confirm flow: `X-Nexus-Dry-Run` preview → Confirm/Cancel
      buttons → real call with `Idempotency-Key`; 10-minute expiry
- [x] Buttons: callback → the declared (or `hidden`) command on the same app only
- [x] `POST /notify`: per-app token, `priority`, 24 h `dedup_key`, rate limit
      (30/h/app default), audit row per notification
- [x] `/status` (health of every registered app), `/help` (every app's commands)
- [x] Deterministic slash fast path: `/<command> [args]` for any declared
      command, `/<app>:<command>`, `slash_aliases`; no LLM
- [x] Scheduler target `app_report`, resolved from the manifest
      (`tradewatch-daily`, shipped disabled)
- [x] Operator doc: `docs/APPS.md`
- [ ] A reference "hello" app in `examples/hello-app/` that passes the
      guide's contract test; it's the template for new apps. *(Now the first
      item of N1.)*
- [x] Docs: JOURNAL note on `host.docker.internal` + `extra_hosts` for
      host-run apps on Linux

## Milestone 4.5: Portfolio agent + host-app registration
Owner-only; see the true-north exception above and `docs/PORTFOLIO-MERGE.md`.
Retires the Mac launchd orchestrator, whose bot went silent whenever the
laptop slept.

**Host-first, graduate later (owner decision, 2026-09-29 — supersedes
PORTFOLIO-MERGE decision 2).** An app under active iteration runs on the
host from whatever folder it lives in, and *registers* with Nexus so it is
reachable over Telegram without editing the nexus codebase. Moving it into
`docker-compose.yml` is a later, optional graduation step for apps that
have proven useful. The goal is that "Claude built me a task app in five
minutes" can be talking to Telegram the same afternoon, and be iterated on
for days, without a nexus commit.

**The registry is the general mechanism for future apps, not a
portfolio-specific shortcut (owner decision, 2026-09-30).** Portfolio is
the first consumer. Any later host app — another tracker, a task board,
whatever gets built next — reaches chat the same way: register, declare
its read commands, done. See `CLAUDE.md`'s PORTFOLIO-MERGE revision notes.

**Superseded 2026-12-27:** this milestone's goals were met another way.
- [x] Registered-apps config, generic command adapter, manifest-declared
      fixed command sets, `/status`: built as **H2** (`config/apps.yaml`,
      `docs/APPS.md`), for reads *and* confirmed writes
- [x] `host.docker.internal` / cross-compose networking: JOURNAL #14
- [x] ~~`app/agents/portfolio.py`, local-LLM edit parsing, accuracy probe,
      router entry, port of the 16 orchestrator tests, "things to
      preserve"~~: the portfolio lives in the **Trade Watch** app (its own
      repo, CSV import per broker), reached through H2. No portfolio agent
      in the hub
- [ ] (Owner, on the Mac) remove the old launchd orchestrator with
      `scripts/uninstall_service.sh` once Trade Watch's portfolio is trusted

## Milestone 4.6: Leave n8n, part 2 — Google imports + decommission
The hardest part to leave n8n, so it is deliberately last.

> **2026-12-10:** under the hub/app direction, the Google login belongs to
> whichever app owns family/calendar data, not the hub. Deferred: n8n keeps
> running only the two Google import workflows until a standalone family
> app (or this milestone) replaces them. Everything else leaves n8n via M4
> cutover + H1.

- [ ] Move the Calendar and Gmail imports into the backend: Google API
      client plus OAuth token storage (the n8n credential store goes away,
      so tokens need somewhere to live)
- [x] Turn off Tailscale Funnel — nothing needs a public inbound URL once
      Telegram is long-polling and no webhooks remain. **Done 2026-12-28**
      (ahead of the import move: the imports only make outbound calls)
- [ ] Drop the `n8n` service from the default `docker-compose.yml`
      entirely (keep `docker/optional-n8n/` for anyone who still wants
      the visual builder for their *own* custom workflows on top)
- [ ] Rewrite `docs/SETUP.md` for the n8n-free path; update README and
      JOURNAL (the n8n gotchas become historical context, not live advice)

## Milestone 5: Bundled small local LLM (CPU / small GPU)
Goal: "connect LLM" means "already there," not "separately install Ollama
and pick a model."

- [ ] Add an `ollama` service to `docker-compose.yml`, auto-pulling a
      default model on first start
- [ ] Default model: CPU-friendly, not the current `qwen3.5:9b` — 2026
      landscape points at a Qwen3.5/Qwen2.5-class 3-4B model at Q4
      quantization as the sweet spot (verify against current options
      before locking this in, this space moves fast)
- [ ] Document a lighter fallback (~1.5B class) for genuinely constrained
      hardware
- [ ] Re-run the M3 date-accuracy probe (11/11 on qwen3.5:9b) against
      whatever ships as the new default — don't assume it holds

## Milestone 6: Harden core agents for the smaller default model
Goal: stock/calendar/tasks must work solidly on the bundled model, not
just the larger one M1-M3.5 happened to be built against.

- [ ] Re-run classify/extract accuracy checks against the new default
- [ ] `temperature: 0` (done) + few-shot examples (done for email
      extraction, M3.5) — extend few-shot examples to the other classify
      prompts if the smaller model needs them
- [ ] Gmail import stays *out* of the alpha happy path — it's the most
      setup-heavy feature built so far (Google Cloud project, OAuth
      consent screen, restricted scopes). Keep it working and documented,
      but as an advanced/optional add-on, not part of guided setup

## Milestone 7: Guided setup, no Cloud Console required
Goal: "connect Telegram" is paste-a-token-and-go. "Connect Google" is
explicitly deferred out of the alpha critical path, not half-solved.

- [ ] A short guided first-run flow (CLI prompt or minimal local web
      page) for: Postgres password, Telegram bot token (link to
      @BotFather), local model choice — no `.env` hand-editing for the
      core path
- [ ] `docs/SETUP.md` rewritten around this flow
- [ ] Document Google Calendar/Gmail import explicitly as an advanced,
      optional add-on requiring the user's own Google Cloud project — not
      part of the "few minutes" guided path
- [ ] (Backlog, not alpha) a shared/managed OAuth client so "Connect
      Google Calendar" becomes one click, like Zapier/IFTTT — needs
      Google app verification and someone to own the shared client; a
      real product decision, not a code task

## Milestone 8: The multi-agent payoff
Goal: one simple, cheap feature that makes "this is one system, not five
separate single-purpose bots" tangible from day one.

- [ ] Top-level `/heartbeat` combining every agent's heartbeat into one
      daily digest instead of separate per-agent pings — still silent
      when nothing anywhere is notable
- [ ] First-message onboarding: a brand-new chat's first reply explains
      what the bot can do and prompts a first action (ask about a ticker /
      add an event) — zero new integrations, pure UX polish
- [x] `/help` prints each agent's fixed command set explicitly —
      reinforces the "scoped, not open-ended" safety story in-product,
      not just in docs (done in H2: `/help` lists every app's declared commands)

---

## Long-term tracks N1–N7: personal app platform
Plan and rationale: [`docs/LONG-TERM-ROADMAP.md`](docs/LONG-TERM-ROADMAP.md).
Order: N2 in parallel; N1 → N3 → N7; N1 → N4 → N5 → N6. Each track gets its
own plan doc when it starts.

### N1: App runtime and template
- [ ] Reference template app (FastAPI + SQLite + one page) that passes the
      contract test; closes H2's open "hello app" item
- [ ] Data root `~/Nexus/apps/<app>/{app,data,notes,files}`, open formats only
- [ ] Runtime in the hub: install / start / stop / remove, a port per app,
      health check, restart on crash, auto-registration (no hand edit of `apps.yaml`)
- [ ] Contract v0.2: `ui` page path, `storage` declaration, `display`/icon block
- [ ] Each app is limited to its own folder; documented and tested

### N2: Trade Watch as the reference complex app
- [x] Telegram gateway cutover (2026-12-19)
- [x] Phase 3 step 2: retire the in-hub stock agent, unpublish n8n "Stock Heartbeat" (2026-12-27)
- [x] Phase 3 step 3: enable `tradewatch-daily` (2026-12-27)
- [x] Trade Watch joins `docker_default` permanently (its `compose.yaml`, network `hub`)
- [ ] Its UI is reachable inside the desktop and mobile apps via the hub (with N4/N5)

### N3: Coding agent (app builder)
- [ ] Description + follow-up questions → a filled-in N1 template, committed to git
- [ ] Gate: contract test + app tests pass → preview → user taps Install
- [ ] Versions and one-tap rollback (git per app)
- [ ] No network and no access outside the app folder unless approved at install
- [ ] Benchmark of about 10 app requests; pick the model (local 35B-class first,
      cloud only if needed; owner decision)

### N4: Desktop app (PC)
- [ ] Tauri shell + Python hub sidecar; macOS, Windows, Linux
- [ ] Tray, app library, app view, build-an-app flow, status/logs
- [ ] Bundled local LLM (with M5) and guided first run (with M7)
- [ ] Backup / export of the data root
- [ ] Headless (mini-PC) mode stays supported

### N5: Mobile app and pairing
- [ ] QR pairing with per-device keys; list and revoke devices on the PC
- [ ] Connectivity over Tailscale; hosted relay later and optional
- [ ] PWA first: chat channel, push (`/notify`, scheduler), app pages, camera upload
- [ ] Native (Expo) only for gaps: background upload, share sheet, iOS push

### N6: Build, run and manage apps from mobile
- [ ] Start / stop / update / roll back / delete apps from the phone
- [ ] Start a coding-agent build from the phone and approve the preview there
- [ ] Per-app storage and last-backup view

### N7: Included sample apps (built with N3 where possible)
- [ ] Notes: Markdown files, tags, search, "note: …" from chat
- [ ] Events: dates and reminders via the scheduler (later absorbs the family agent's calendar)
- [ ] Photo index: mobile capture → PC folder, sidecar metadata, search;
      optional local vision tagging/OCR
- [ ] Trips: itinerary, notes, links, photos per trip

---

## Post-alpha (do not pull from these until Milestones 4-8 are done)

## Milestone 9: Project Agent
Generalized from the old "Home Project Tracker" — any big multi-step effort
(job interview, home improvement, personal build), not just home projects.

- [ ] Schema: `projects` (name, `domain?`, status, priority, cadence,
      next_action, notes/log, created_at)
- [ ] `/agents/project/handle` — add / list / update / close, log progress
- [ ] Tasks attach to a project via `tasks.project_id`
- [ ] `/agents/project/heartbeat` — stale-project nudge + cadence-based
      check-in prompt
- [ ] (Optional, later) Claude Code headless integration for
      software-type projects — separate sub-milestone, not required

## Milestone 9.5: Task subcommands in the stock agent
- [x] ~~`/agents/stock/handle` recognises `task` intents~~ **Superseded 2026-12-27:** the stock
      agent was retired. Stock to-dos would be a Trade Watch feature

## Milestone 10: News Curation Agent
- [ ] RSS ingestion
- [ ] Relevance scoring + feedback-adjusted source weighting
- [ ] Heartbeat: scheduled digest delivery

## Backlog / Not Scheduled
- [x] **Trade Watch** standalone app: own repo, own milestones T0–T7, see
      `docs/apps/TRADEWATCH-PLAN.md`. Connected through H2 (2026-12-18); the
      in-hub stock agent was retired 2026-12-27. Further work is tracked in N2
- [ ] **Edge LLM track: Qwen4-35B-A3B on the Qualcomm IQ9 (`aimiq9`).**
      Separate workstream (own branch/session), integrated only via
      `LLM_BASE_URL`. Needs an OpenAI-compatible mode in `app/llm.py`
      (llama.cpp's `llama-server` doesn't speak Ollama's `/api/generate`).
      Phase 1: llama.cpp CPU/Adreno GPU (OpenCL) at Q4. Phase 2 (optional):
      Hexagon NPU via QNN/Genie. Re-run the router/date accuracy probes
      before switching the default
- [ ] Trip planner (distinct from the N7 Trips tracker app; see separate MVP brief — likely needs LangGraph-style
      multi-step research, different shape from the other agents; treat as
      its own track, not a milestone in this sequence)
- [ ] Packaged installer (Windows/Mac): now N4, the desktop app
- [ ] Multi-user / family-shared permissions
- [ ] "All open tasks across every domain" query (enabled by the shared
      `tasks` table — trivial once >1 domain uses it)
- [ ] Shared/managed Google OAuth client + app verification (see M7) —
      commercial/hosted-tier territory, not core open-source scope
- [ ] Custom mobile/desktop client apps (now N4/N5; the commercial note below still applies)
      (Home Assistant / Plex / Nextcloud style: free self-hosted core
      stays fully capable forever, paid tier is convenience — a polished
      client, optional hosted relay — never a gate on core functionality)

---

## Suggested GitHub setup

```bash
# Create milestones (repeat per milestone above)
gh api repos/:owner/:repo/milestones -f title="M1: Python Backend Migration"

# Create issues under a milestone (repeat per checklist item)
gh issue create --title "Implement /agents/stock/handle" \
  --milestone "M1: Python Backend Migration" \
  --body "See api-spec-v0.1.md section 2"
```

Or simpler: paste each Milestone section directly into GitHub's Projects
UI as a new view, one card per checkbox line — faster than scripting this
for a project this size.
