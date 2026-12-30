# Building a Nexus App — Integration Guide (contract v0.1)

How to build a **standalone web app** that works fully on its own and can
later be connected to **Nexus** so it can talk to you over Telegram, run on a
schedule, and push alerts.

> **Status:** this is the target contract. The hub side (app registry,
> generic scheduler, `/notify`) is ROADMAP milestones **H1–H2**. Build apps
> against this guide now. Integration then means adding one config line to the hub.

---

## 1. The model: hub and apps

```
                ┌──────────────── Nexus hub ─────────────────┐
 Telegram  ───► │ channel ─► router ─► command call ─────────┼──► App A  (own UI, own DB)
 (desktop       │                                            │
  later)   ◄─── │ scheduler ─► report call ─► alert? ─► send │──► App B
                │ POST /notify ◄──────────── app pushes ─────┼─── App C
                └────────────────────────────────────────────┘
```

| The **app** owns | The **hub** owns |
|---|---|
| Its domain logic, data, and database | Channels (Telegram now, desktop later) |
| Its own browser UI | Figuring out which app and command a message means (LLM router) |
| Deciding *what* is worth reporting | Deciding *when* to ask (scheduler) |
| Building previews for writes that need confirmation | Showing the Confirm/Cancel buttons to the user |
| Its own release cycle and milestones | The user's identity and access (owner only) |

**Rules:**

1. **Standalone first.** The app is fully usable from its browser UI with the
   hub switched off. Nexus is an extra way in, not a dependency.
2. **Fixed, declared command set.** Everything chat can do is listed in the
   app's manifest. The hub never calls anything that isn't declared. This is
   the project's core promise (CLAUDE.md decision 4): scoped, never
   open-ended tool execution.
3. **HTTP + JSON only.** No shared database, no shared code imports. The
   manifest and the endpoints below are the whole contract.
4. **Silent by default.** Reports and pushes only fire when something is
   worth a message (the heartbeat pattern, `docs/HEARTBEAT.md`).

---

## 2. Recommended stack and layout

Not mandatory, since the contract is plain HTTP. This is the default that matches nexus-backend:

- Python 3.12, **FastAPI**, `pydantic-settings` for config, `httpx` for outbound calls
- **SQLite** (WAL mode) by default; Postgres when the app needs it
- UI: Jinja2 + HTMX for simple apps, or a Vite SPA served by the same process
- `pytest`, a `Dockerfile`, and a `.env.example`

```
my-app/
├── app/
│   ├── main.py            FastAPI app: UI routes + API routes + /nexus/*
│   ├── config.py          env-driven settings
│   ├── domain/            pure logic, no HTTP, unit-tested
│   ├── api/               JSON endpoints (used by the UI *and* the hub)
│   ├── nexus/             manifest.py, auth.py, notify.py: the integration layer
│   └── ui/                templates/static, or the SPA build
├── tests/
│   └── test_nexus_contract.py
├── Dockerfile
├── .env.example
└── README.md
```

Keep the `nexus/` folder thin. Command endpoints should call the same domain
functions the UI uses, so the UI and chat can never disagree.

---

## 3. Required endpoints

| Endpoint | Purpose |
|---|---|
| `GET /health` | `{"status": "ok", "version": "0.3.1"}`, used by the hub for status checks |
| `GET /nexus/manifest` | The manifest (section 4). The hub fetches it at startup and on reload |
| Each command in the manifest | Reads and writes callable from chat |
| Each report in the manifest | Scheduled "anything to tell the user?" checks |

The UI can live at `/` or anywhere else; put its URL in the manifest's `ui_url`.

---

## 4. The manifest

Served as JSON from `GET /nexus/manifest`. Example for a stock tracker:

```json
{
  "schema_version": "0.1",
  "name": "tradewatch",
  "display_name": "Trade Watch",
  "version": "0.3.1",
  "description": "Real-time stock monitoring, portfolio view and trade suggestions.",
  "router_examples": ["how's NVDA doing", "watch TSLA", "any suggestions today?", "show my portfolio"],
  "ui_url": "http://localhost:8100/",
  "commands": {
    "quote": {
      "description": "Current price and day change for one ticker",
      "method": "GET",
      "path": "/api/quote/{ticker}",
      "args": {"ticker": {"type": "ticker", "required": true}},
      "examples": ["price of AAPL", "how is NVDA"]
    },
    "watch_add": {
      "description": "Start monitoring a ticker with a named strategy",
      "method": "POST",
      "path": "/api/watch",
      "args": {
        "ticker":   {"type": "ticker", "required": true},
        "strategy": {"type": "enum", "values": ["rsi_reversal", "ma_cross"], "required": false}
      },
      "confirm": true,
      "examples": ["watch TSLA", "track AMD with ma_cross"]
    },
    "suggestion_ack": {
      "description": "Acknowledge a trade suggestion",
      "method": "POST",
      "path": "/api/suggestions/{id}/ack",
      "args": {"id": {"type": "integer", "required": true}},
      "hidden": true
    }
  },
  "reports": {
    "daily_summary": {
      "description": "After-close summary: suggestions made, portfolio change",
      "method": "POST",
      "path": "/api/reports/daily",
      "default_schedule": {"cron": "15 13 * * 1-5", "tz": "America/Los_Angeles"}
    }
  }
}
```

### Field reference

| Field | Notes |
|---|---|
| `schema_version` | `"0.1"`. The hub refuses manifests with an unknown major version |
| `name` | Unique within the hub, `[a-z0-9_-]+`, stable over time (used in config and logs) |
| `description`, `router_examples` | What the LLM router reads to decide "is this message for this app?" Write them for that purpose |
| `commands.<name>` | `[a-z0-9_]+`. `description` and `examples` help the router pick the command and fill its args |
| `method`, `path` | `{arg}` placeholders in `path` are filled from args. The rest go in the query string (GET/DELETE) or the JSON body (POST/PUT/PATCH) |
| `args.<name>.type` | `string`, `integer`, `number`, `boolean`, `ticker` (uppercased A–Z/./-), `date` (hub resolves "next friday" to an ISO date deterministically, never via the LLM), `enum` (with `values`) |
| `confirm` | `true` → the hub shows a preview and Confirm/Cancel before running it (section 6) |
| `hidden` | `true` → never offered to the router; only reachable from buttons the app sent |
| `reports.<name>` | Must return the report contract (section 5). `default_schedule` is a suggestion; the hub's own config decides |

---

## 5. Response contracts

### Command response (HTTP 200)

```json
{
  "text": "NVDA $912.40 (+2.3%)",
  "data": {"price": 912.40, "change_pct": 2.3},
  "buttons": [
    {"label": "Watch it", "command": "watch_add", "args": {"ticker": "NVDA"}},
    {"label": "Open chart", "url": "http://localhost:8100/t/NVDA"}
  ]
}
```

- `text` (required): ≤ 3500 characters, already phrased for a human. The
  hub sends it as is. Keep exact amounts out of `text` if you don't want
  them in chat history.
- `format` (optional, added 2026-12-29 as change C1): `"plain"` (default)
  or `"html"`. See "Text format" below.
- `data` (optional): machine-readable, for future clients (desktop UI). Telegram ignores it.
- `buttons` (optional, ≤ 6): either `command` + `args`, which must be a
  command in *your* manifest (the hub calls it when the button is pressed),
  or `url`.

### Text format (`format`)

Applies to every text an app sends: command `text`, confirm `preview`,
report `text` and `/notify` `text`. Leave it out for plain text, sent as is
(a `<` or `&` is fine).

With `"format": "html"` the hub sends the text to Telegram with
`parse_mode=HTML`. Use only Telegram's HTML subset: `<b>`, `<i>`, `<u>`,
`<s>`, `<code>`, `<pre>`, `<a href="…">`, `<blockquote>`, and escape every
`<`, `>` and `&` in your own data (`html.escape(value, quote=False)`).
Newlines are kept; there is no `<br>` or `<p>`. A `<pre>` block is
monospace, which is the only way to get aligned columns:

```json
{"text": "<b>Largest holdings</b>\n<pre>TSM   9%  -1.38%\nDELL  5%  +0.33%</pre>", "format": "html"}
```

Phones show about 35 monospace characters per line before a `<pre>` row
wraps, so keep table rows short.

What the hub guarantees:
- The `App:` label it puts in front of reports and `/notify` text is escaped.
- Text over the limit is turned into plain text before it is cut, never cut
  mid-tag.
- If Telegram rejects the HTML, the same message is resent as plain text
  (tags removed, entities decoded), so a markup bug loses formatting, not
  the message.
- Channels without rich text (the old `/handle` HTTP path) get plain text.

### Errors

Use a 4xx status with `{"error": {"code": "unknown_ticker", "message": "Couldn't find ZZZZ."}}`.
The hub shows `message` to the user. A 5xx or timeout shows a generic
"<app> is unavailable" message. The default timeout is **10 s**, so commands must be fast.
Push long-running work to a background task and report back via `/notify`.

### Report response (HTTP 200)

```json
{"alert": false}
```
or
```json
{"alert": true, "text": "2 suggestions today:\n• BUY AMD (rsi_reversal)\n• TRIM NVDA (target hit)", "buttons": [...]}
```

The same `{alert, text}` contract the existing stock and family heartbeats use.
**The app decides what is notable and is responsible for de-duplication**: a
report called twice must not announce the same event twice.

---

## 6. Writes that need confirmation

For a command with `"confirm": true`, the hub makes two calls:

1. **Preview:** the same request plus the header `X-Nexus-Dry-Run: 1`. Validate the
   args, change nothing, and return `{"preview": "Start watching TSLA with rsi_reversal (5m bars)?"}`.
2. The user presses **Confirm**. The hub repeats the request without the header,
   plus `Idempotency-Key: <uuid>` (the same key on retries). Do the write
   once per key and return a normal command response.

Previews expire in the hub after 10 minutes. If anything the preview depended
on has changed by the second call, return 409 with a message. The hub then
shows it and the user starts over.

---

## 7. Pushing to the user: `POST {NEXUS_URL}/notify`

For events the app detects on its own, such as a real-time signal:

```http
POST /notify
Authorization: Bearer <NEXUS_NOTIFY_TOKEN>
Content-Type: application/json

{
  "app": "tradewatch",
  "text": "BUY signal: AMD crossed above VWAP with RSI 31 → 38 (rsi_reversal, 5m)",
  "priority": "high",
  "dedup_key": "sig-AMD-rsi_reversal-2026-12-10T14:35",
  "buttons": [
    {"label": "Acknowledge", "command": "suggestion_ack", "args": {"id": 412}},
    {"label": "Open", "url": "http://localhost:8100/suggestions/412"}
  ]
}
```

- `priority`: `normal` (may be batched or held during quiet hours) or `high` (sent now).
- `format`: optional, `"plain"` or `"html"`, as in section 5.
- `dedup_key`: the hub drops a repeat key within 24 h, as a safety net. Still de-dupe in the app.
- Responses: `202` accepted, `401` bad token, `429` rate-limited (default 30/hour per app).
- Write a small notifier interface in the app, `Notifier.send(...)`, with a
  `NexusNotifier` and a `LogNotifier`. Then the app runs without the hub
  (notifications go to the log and the UI).

---

## 8. Auth, network, identity

- **Hub → app:** `Authorization: Bearer <APP_TOKEN>` on every `/api/*` call
  the hub makes. The app checks it against its own `APP_TOKEN` env var. The
  browser UI uses its own session; don't let the hub token stand in for UI login.
- **App → hub:** `Authorization: Bearer <NEXUS_NOTIFY_TOKEN>`, issued per app in the hub config.
- **Network:** bind to `127.0.0.1` or an internal Docker network. Reach the UI
  from other devices through Tailscale Serve, never a public port. Don't
  assume the LAN is trusted.
- **Identity:** the hub sends `X-Nexus-User` (the Telegram user ID) and
  `X-Nexus-Channel` (`telegram`). Nexus is single-owner today; log these and
  don't build multi-user logic on them yet.

---

## 9. Configuration (env vars)

| Var | Example | Notes |
|---|---|---|
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8100` | Pick a unique port per app (8100, 8110, ...) |
| `APP_TOKEN` | random 32+ bytes | Expected on hub → app calls |
| `NEXUS_URL` | `http://nexus-backend:8000` | Empty → run standalone with `LogNotifier` |
| `NEXUS_NOTIFY_TOKEN` | from hub config | |
| `DATABASE_URL` | `sqlite:///data/app.db` | Keep `data/` out of git |
| `TZ` | `America/Los_Angeles` | Store timestamps in **UTC**; convert only for display |

---

## 10. Contract test (put this in every app)

```python
# tests/test_nexus_contract.py
import re

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
HDR = {"Authorization": "Bearer test-token"}  # set APP_TOKEN=test-token in conftest
ARG_TYPES = {"string", "integer", "number", "boolean", "ticker", "date", "enum"}


def test_health():
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["version"]


def test_manifest_shape():
    m = client.get("/nexus/manifest").json()
    assert m["schema_version"].startswith("0.")
    assert re.fullmatch(r"[a-z0-9_-]+", m["name"])
    assert m["description"]
    for name, cmd in m["commands"].items():
        assert re.fullmatch(r"[a-z0-9_]+", name)
        assert cmd["method"] in {"GET", "POST", "PUT", "PATCH", "DELETE"}
        assert cmd["path"].startswith("/")
        for arg in cmd.get("args", {}).values():
            assert arg["type"] in ARG_TYPES
            if arg["type"] == "enum":
                assert arg["values"]
        for placeholder in re.findall(r"{(\w+)}", cmd["path"]):
            assert placeholder in cmd.get("args", {}), f"{name}: {{{placeholder}}} not declared"


def test_hub_calls_require_token():
    m = client.get("/nexus/manifest").json()
    cmd = next(c for c in m["commands"].values() if "{" not in c["path"])
    assert client.request(cmd["method"], cmd["path"]).status_code == 401


def test_reports_follow_alert_contract():
    m = client.get("/nexus/manifest").json()
    for rep in m.get("reports", {}).values():
        body = client.request(rep["method"], rep["path"], headers=HDR).json()
        assert isinstance(body["alert"], bool)
        assert (not body["alert"]) or body["text"]
```

Add per-command tests for your own success and error cases, and a dry-run test for every `confirm: true` command.

---

## 11. Integrating with the hub (once H2 ships)

1. Run the app and check that `curl -H "Authorization: Bearer $APP_TOKEN" localhost:8100/nexus/manifest` works.
2. Add it to the hub's `config/apps.yaml`:
   ```yaml
   - name: tradewatch
     base_url: http://host.docker.internal:8100   # host-run app; or http://tradewatch:8100 in compose
     token_env: TRADEWATCH_APP_TOKEN
     notify_token_env: TRADEWATCH_NOTIFY_TOKEN
   ```
3. Add scheduler jobs for the reports you want:
   ```yaml
   - app: tradewatch
     report: daily_summary
     cron: "15 13 * * 1-5"
     tz: America/Los_Angeles
   ```
4. Restart the hub (or send `/reload`). `/status` in Telegram shows the app's health, and `/help` lists its commands.

No nexus-backend code change is needed. If you find yourself needing one, the
contract is missing something: raise it as a hub change, not an app workaround.

---

## 12. Ready-to-integrate checklist

- [ ] Works end to end from its own UI with `NEXUS_URL` unset
- [ ] `/health` and `/nexus/manifest` respond; the contract test passes
- [ ] Every chat-reachable action is a declared command; writes that change state use `confirm: true`
- [ ] Reports are silent on normal days and never repeat the same event
- [ ] Tokens are checked; the app binds to `127.0.0.1` or the internal network only
- [ ] Timestamps are stored in UTC; the timezone is configurable
- [ ] README covers how to run the app standalone and how to register it with Nexus
