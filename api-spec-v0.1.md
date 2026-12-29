# Python Backend API Spec — v0.1

Purpose: replace n8n's in-node logic (HTTP Request bodies, Code node JS,
inline SQL) with a small set of real, testable Python endpoints. n8n's job
shrinks to: receive Telegram message → POST to one endpoint → send back
whatever text comes back.

Each endpoint below corresponds to logic that currently lives inside an
n8n node. Build in the order listed — this order matches what's already
working in n8n, so each migration step is a direct, verifiable port, not a
redesign.

Stack assumption: FastAPI + the existing Postgres instance + your existing
LLM endpoint (local Ollama or Claude API) + Alpha Vantage.

---

## 0. Router (built in Milestone 3, once the family agent exists)

```
POST /router/classify
  body:    { "message": "when is mom's birthday" }
  returns: { "agent": "stock" | "family" | "unknown" }
```
Local Ollama, one classification call. The router only picks the agent — it
does NOT sub-classify (each agent's `/handle` does its own action parsing).
This keeps the router decoupled from every agent's internal command set.

n8n calls this first, then dispatches the raw message to the chosen agent's
`/handle`. `unknown` → a "here's what I can do" reply.

---

## 1. Stock Agent — v0.1 required endpoints

This is the actual v0.1 scope. Everything else in this doc is roadmap
context, not required to ship.

> **Retired 2026-12-27.** The `/agents/stock/*` endpoints below were removed
> with the stock agent; the standalone Trade Watch app replaces them. Kept
> as the historical M1 spec.

### 1.1 Classify
```
POST /agents/stock/classify
  body: { "message": "what is AAPL trading at" }
  returns: { "action": "check", "ticker": "AAPL" }
```
Direct port of: HTTP Request (Ollama) node + Code (parse) node.

### 1.2 Check price
```
POST /agents/stock/check
  body: { "ticker": "AAPL" }
  returns: { "text": "AAPL: $227.14 (+0.8%)" }
  errors: { "text": "Couldn't find data for that ticker." }
```
Direct port of: HTTP Request (Alpha Vantage) node + formatting Code node.

### 1.3 Add to watchlist
```
POST /agents/stock/add
  body: { "ticker": "AAPL" }
  returns: { "text": "Added AAPL to your watchlist." }
```
Direct port of: Postgres INSERT node (`ON CONFLICT DO NOTHING`, `UPPER()`).

### 1.4 Remove from watchlist
```
POST /agents/stock/remove
  body: { "ticker": "AAPL" }
  returns: { "text": "Removed AAPL from your watchlist." }
  or:     { "text": "AAPL wasn't on your watchlist." }
```
Direct port of: Postgres DELETE...RETURNING node + Code node (the
`removedTicker` optional-chaining fix).

### 1.5 List watchlist
```
GET /agents/stock/list
  returns: { "text": "Your watchlist:\nAAPL\nTSLA" }
  or:      { "text": "Your watchlist is empty." }
```
Direct port of: Postgres SELECT node + formatting Code node.

### 1.6 Heartbeat (new — not yet built in n8n, see roadmap)
```
POST /agents/stock/heartbeat
  body: {}  (no input — reads full watchlist itself)
  returns: { "alert": false }
  or:      { "alert": true, "text": "TSLA down 6.2% today — biggest mover on your list." }
```
This is the OpenClaw-pattern addition: called on a schedule (n8n Cron
node), checks all watchlist tickers against a threshold rule, returns
`alert: false` (nothing sent to Telegram) on a normal day, or `alert: true`
with text on a notable move. Deterministic threshold logic + one LLM call
only to phrase the "why," not to decide whether to alert.

---

## 2. One combined endpoint (alternative to 1.1–1.5, pick one style)

Instead of 5 separate endpoints, you could expose one:
```
POST /agents/stock/handle
  body: { "message": "what is AAPL trading at" }
  returns: { "text": "AAPL: $227.14 (+0.8%)" }
```
This does classify + route + execute internally and n8n only ever calls
this one endpoint. **Recommended** — matches the "thin n8n" goal most
directly: n8n workflow becomes Trigger → HTTP Request → Telegram reply,
three nodes total, regardless of how many commands the agent supports
internally.

---

## 3. Future agents (stubbed shape only — not part of v0.1)

Not to be built yet. Listed so the pattern is visible in advance and each
future agent's endpoint count doesn't come as a surprise.

```
POST /agents/family/handle       — calendar/reminder/school-activity commands
POST /agents/family/heartbeat    — daily digest of upcoming dates

POST /agents/task/handle         — add/update/list/close tracked items
POST /agents/task/heartbeat      — stale-item nudges

POST /agents/home-project/handle — log progress, list projects
POST /agents/home-project/heartbeat — weekly check-in prompt

POST /agents/news/handle         — on-demand digest request
POST /agents/news/heartbeat      — scheduled digest delivery
```

---

## 4. Family Agent — import (Milestone 3.5)

```
POST /agents/family/import
  body: { "items": [
    { "source": "gcal" | "email", "external_id": "string",
      "title": "string", "event_date": "YYYY-MM-DD",
      "start_time": "HH:MM" | null, "end_time": "HH:MM" | null,
      "location": "string" | null, "notes": "string" | null,
      "recurrence": "yearly" | "monthly" | "weekly" | null }
  ] }
  returns: { "inserted": 2, "updated": 1 }
```
Idempotent upsert into `family_events`, keyed on `(source, external_id)` —
re-running an import (a daily GCal sync, a re-processed email) refreshes
existing rows instead of duplicating them. This is the common write path
both the Google Calendar workflow and the Gmail confirm-loop call; neither
GCal- nor Gmail-specific parsing happens here, only already-normalized
items.

```
POST /agents/family/import/extract
  body: { "subject": "string", "body": "string", "message_id": "string",
          "html": "string" | null, "received": "ISO datetime string" | null }
  returns: { "candidate": {
    "id": 7, "title": "string", "date": "YYYY-MM-DD",
    "time": "HH:MM" | null, "location": "string" | null
  } | null }
```
Local-LLM extraction (same Ollama classify pattern as `/agents/family/handle`)
for the Gmail confirm loop: given an email's subject/body, decide whether
it describes a dated event and, if so, queue it in
`pending_family_imports` and return the candidate. `candidate: null` means
"not an event," "date unresolvable," or "already queued/handled" (deduped
by `message_id`, so a re-run of the Gmail workflow never re-prompts).
`html` is an optional fallback the endpoint strips tags from itself when
`body` is empty (some messages have no plain-text part) — n8n forwards
both raw fields rather than deciding which to use, keeping that choice in
Python rather than in the workflow. `received` is the email's own Date
header — relative phrases ("this Friday") resolve against that instead of
whatever day the email actually gets processed/confirmed on, which can
drift if there's a lag.
Nothing is written to `family_events` here — that only happens when the
user replies `"confirm <id>"` to `/agents/family/handle`, which reuses
`/agents/family/import`'s upsert path with `source: "email"`. A `"skip
<id>"` reply just discards the pending row.

---

## Progress checklist (update as you build)

- [x] `/agents/stock/handle` (combined) — classify + route + check/add/remove/list
- [x] `/agents/stock/heartbeat` — deterministic threshold scan, no LLM
- [x] n8n workflow simplified to Trigger → HTTP Request → Telegram reply
- [x] `/router/classify` — agent dispatch (stock | family), local Ollama
- [x] `/agents/family/import` — idempotent upsert by (source, external_id)
- [x] `/agents/family/import/extract` — Gmail candidate extraction + confirm-loop queue
