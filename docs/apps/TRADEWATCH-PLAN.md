# Trade Watch — Standalone Trading App Plan

Working name **`tradewatch`**. A standalone web app that monitors stocks in
real time against **your own indicator algorithms**, keeps your portfolio,
produces **trade suggestions**, shows everything in a local web UI, and
reaches you through Nexus (Telegram) when you're away.

Built to [`docs/APP-INTEGRATION-GUIDE.md`](../APP-INTEGRATION-GUIDE.md):
fully usable alone, and connected to Nexus later with one config entry.
Lives in its own repo with its own milestones (T0–T7 below). The existing
Nexus stock agent stays until this replaces it.

---

## 1. What it does (user stories)

- **At the computer:** I open `http://<host>:8100` and see my portfolio, live
  prices for my watchlist, charts with my indicators drawn on them, and a list of open
  suggestions with the reasoning behind each.
- **Rules:** I attach a strategy (my algorithm plus its parameters) to a ticker
  and timeframe, e.g. "AMD, 5-minute bars, `rsi_reversal(rsi_len=14, oversold=30)`".
  The app evaluates it on every new bar during market hours.
- **Away:** when a strategy fires, I get a Telegram message with the
  suggestion and buttons (Acknowledge / Dismiss / Open). After the close I
  get a short daily summary, and nothing at all on a quiet day.
- **From chat:** "watch TSLA with ma_cross", "how's my portfolio", "any
  suggestions?", "stop watching AMD".
- **Validate before trusting:** I replay any strategy over historical data and
  see every signal it *would* have produced, using the same code path as live.

**Boundary (v1):** suggestions only. The app never places orders and holds
no broker trading credentials. It may read a broker account for positions. Order execution
would be a separate, deliberate decision later.

---

## 2. Where it runs

Real-time monitoring has to keep running when the laptop is asleep, so the
app runs on the **always-on host** (the mini PC). "Local web app" means a
browser on your laptop pointed at it over Tailscale (`http://<host>:8100`,
via Tailscale Serve). During development it runs on the laptop the same way.

```
 laptop browser ──tailnet──►  tradewatch (mini PC, 127.0.0.1:8100 + Tailscale Serve)
                                   │  push: POST /notify
                                   ▼
                              Nexus hub ──► Telegram (phone)
```

---

## 3. Architecture

```
 ┌────────────┐   ticks/bars   ┌──────────────┐   bars   ┌────────────────┐
 │ Market data│ ─────────────► │ Bar builder  │ ───────► │ Strategy engine│
 │ adapter    │                │ (1m→5m→1h…)  │          │ (your plugins) │
 └────────────┘                └──────┬───────┘          └───────┬────────┘
   ▲ live stream / replay             │ store                    │ Signal
   │                                  ▼                          ▼
   │                           ┌────────────┐            ┌───────────────┐
   │   Clock (live | replay)   │  Database  │ ◄───────── │ Suggestion mgr│
   └───────────────────────────│ bars, rules│            │ dedupe/cooldown│
                               │ signals,   │            │ position-aware │
                               │ portfolio  │            └───────┬───────┘
                               └─────┬──────┘                    │
                                     │                ┌──────────┴─────────┐
                              ┌──────▼──────┐         ▼                    ▼
                              │  Web UI     │   Notifier             Nexus API
                              │  (SSE live) │   (Nexus /notify       (/nexus/manifest,
                              └─────────────┘    | log)               commands, reports)
```

Key design points:

1. **One engine, two clocks.** The strategy engine consumes bars from a
   `BarSource`. Live and replay are two implementations of it, so backtests
   run the exact production code. This matters most here, because your algorithms are the product.
2. **Strategies are plugins.** Your algorithms are Python classes behind
   one small interface (section 4). The engine handles data, history windows,
   scheduling and persistence; a strategy only says "given these bars,
   is there a signal?"
3. **Signal ≠ suggestion.** A *signal* is raw strategy output. A
   *suggestion* is what you see: de-duplicated, cooled down, merged with your
   position (e.g. "BUY" on something you already hold at your target weight
   becomes "HOLD, already at target"), and tracked through a lifecycle.
4. **Market data behind an adapter.** Providers differ a lot in what they
   offer and what they cost, so the engine never knows which one is in use.
5. **The UI and Nexus share one API.** Every chat command is an API endpoint
   the UI also uses.

---

## 4. Strategy plugin interface

```python
# app/strategies/base.py
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, Sequence


@dataclass(frozen=True)
class Bar:
    ts: datetime          # bar open, UTC
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Signal:
    action: Literal["buy", "sell", "trim", "add", "exit", "watch"]
    confidence: float                 # 0..1, strategy-defined
    reason: str                       # human-readable, shown in UI and messages
    price: float                      # price at signal time
    indicators: dict[str, float] = field(default_factory=dict)  # values drawn on the chart


class Strategy(Protocol):
    name: str
    timeframe_default: str            # "1m" | "5m" | "15m" | "1h" | "1d"
    warmup_bars: int                  # history needed before the first evaluation

    def __init__(self, **params: float | int | str) -> None: ...

    def evaluate(self, symbol: str, bars: Sequence[Bar]) -> Signal | None:
        """Called once per closed bar. `bars` is oldest→newest, at least
        `warmup_bars` long. Must be pure: no I/O, no global state, so live
        and replay behave identically."""
        ...
```

Example of what you'd drop in:

```python
# app/strategies/rsi_reversal.py
from .base import Bar, Signal
from .indicators import rsi


class RsiReversal:
    name = "rsi_reversal"
    timeframe_default = "5m"

    def __init__(self, rsi_len: int = 14, oversold: float = 30, overbought: float = 70):
        self.rsi_len, self.oversold, self.overbought = rsi_len, oversold, overbought
        self.warmup_bars = rsi_len * 3

    def evaluate(self, symbol, bars):
        closes = [b.close for b in bars]
        prev, now = rsi(closes[:-1], self.rsi_len), rsi(closes, self.rsi_len)
        if prev < self.oversold <= now:
            return Signal("buy", 0.6, f"RSI crossed up through {self.oversold} ({prev:.0f}→{now:.0f})",
                          closes[-1], {"rsi": now})
        if prev > self.overbought >= now:
            return Signal("sell", 0.6, f"RSI crossed down through {self.overbought} ({prev:.0f}→{now:.0f})",
                          closes[-1], {"rsi": now})
        return None
```

Strategies register by `name` and are configured per rule. An indicator
library (`indicators.py`: SMA/EMA/RSI/MACD/VWAP/ATR/Bollinger) is shared, so
your algorithms can compose from it.

---

## 5. Rules (config, editable in the UI)

```yaml
rules:
  - id: amd-rsi
    symbol: AMD
    strategy: rsi_reversal
    params: {rsi_len: 14, oversold: 30, overbought: 70}
    timeframe: 5m
    session: regular            # regular | extended
    cooldown: 2h                # no repeat suggestion for the same rule within this window
    notify: high                # high | normal | ui_only
    enabled: true
```

The source of truth is the `rules` table. YAML import/export is for backup
and versioning your setups.

---

## 6. Data model (first cut)

| Table | Key columns |
|---|---|
| `instruments` | symbol, name, exchange, currency |
| `bars` | symbol, timeframe, ts (UTC), o/h/l/c/v. PK (symbol, timeframe, ts) |
| `rules` | id, symbol, strategy, params JSON, timeframe, session, cooldown, notify, enabled |
| `signals` | id, rule_id, ts, action, confidence, reason, price, indicators JSON |
| `suggestions` | id, signal_id, status (`new`→`acked`/`dismissed`/`expired`), position_context JSON, notified_at |
| `accounts` | id, name, type (manual / broker-readonly) |
| `transactions` | id, account_id, ts, symbol, side, qty, price, fees, note |
| `positions` | derived view from transactions (plus a broker sync snapshot if used) |
| `notifications` | id, suggestion_id, channel, dedup_key, sent_at, result |

SQLite (WAL) first. Move bars to Postgres/TimescaleDB only if tick-level
storage or many symbols at 1-minute bars over years requires it.

---

## 7. Market data

The adapter interface: `stream(symbols, on_trade|on_bar)`, `history(symbol,
timeframe, start, end) -> list[Bar]`, `quote(symbol)`.

**Decision needed before T2:** pick the first provider. What matters is real-time
coverage, how much history it offers, the price, and its terms of use.

| Option | Real-time | Notes |
|---|---|---|
| Alpaca market data | Free tier is IEX-only (one exchange, partial volume); paid tier is full SIP | Websocket + REST, easy Python SDK. Good default to start with |
| Polygon.io (Massive) | Paid plans, full SIP | Strong history and websocket; costs money |
| Finnhub | Free websocket with limits | Fine for prototyping |
| Broker APIs (IBKR / Schwab) | Yes, with an account | Also gives real positions (read-only) |
| Yahoo (unofficial) | Delayed | Development and replay seeding only. Not for live signals |
| Alpha Vantage free | **End-of-day only** | Not suitable for real-time. It caused the one-day alert delay in Nexus |

A market calendar (`exchange_calendars` / `pandas_market_calendars`) gates
evaluation to trading sessions and handles holidays and half days.

---

## 8. Web UI

- **Dashboard:** portfolio value and day P&L, allocation, open suggestions.
- **Watchlist:** live prices (pushed over SSE), sparkline, the latest signal per rule.
- **Symbol page:** candlestick chart with indicator overlays and signal
  markers (TradingView `lightweight-charts`), the rules attached to it, and signal history.
- **Suggestions:** list with filters; acknowledge or dismiss; reasoning and the indicator values at that moment.
- **Rules:** create, edit, enable and disable rules; pick a strategy and edit its parameters.
- **Replay:** pick a rule and a date range, see the signals on the chart, plus counts and (later) basic P&L stats.

Stack: FastAPI + Jinja2 + HTMX + `lightweight-charts`, with SSE for live
updates. That's enough for a single-user local app. Move to a SPA only if the UI outgrows it.

---

## 9. Nexus integration (manifest summary)

| Command | Method & path | Confirm |
|---|---|---|
| `quote` | `GET /api/quote/{ticker}` | |
| `portfolio` | `GET /api/portfolio/summary` (percentages by default) | |
| `suggestions` | `GET /api/suggestions?status=new` | |
| `watch_add` | `POST /api/rules` {ticker, strategy?} | ✓ |
| `watch_remove` | `DELETE /api/rules/by-symbol/{ticker}` | ✓ |
| `rules` | `GET /api/rules` | |
| `suggestion_ack` / `suggestion_dismiss` | `POST /api/suggestions/{id}/ack\|dismiss` | hidden (buttons only) |

| Report | Path | Schedule |
|---|---|---|
| `daily_summary` | `POST /api/reports/daily` | weekdays 13:15 PT (after close) |
| `pending_actions` | `POST /api/reports/pending` | optional: unacknowledged high-priority suggestions older than N hours |

Real-time suggestions go out through **`POST /notify`** (priority taken from
the rule's `notify` setting), with Acknowledge / Dismiss / Open buttons.

---

## 10. Milestones

Each milestone ends deployable, with tests.

### T0 — Skeleton and contract
- [ ] FastAPI app, config, SQLite, Dockerfile, `/health`, `/nexus/manifest` (empty commands)
- [ ] UI shell (layout, nav), plus a contract test copied from the integration guide
- [ ] `Notifier` interface with `LogNotifier`
**Done when:** `docker run` gives a working UI page, and the contract test passes.

### T1 — Portfolio
- [ ] Accounts, transactions (manual entry + CSV import), derived positions, cost basis, P&L
- [ ] Dashboard and holdings views; prices from a simple `quote()` (delayed data is fine here)
- [ ] Decide how this relates to the M4.5 portfolio tracker. Recommended: this app absorbs it
**Done when:** your real portfolio is visible and correct in the UI.

### T2 — Market data and live prices
- [ ] Provider adapter (first provider from section 7) + market calendar
- [ ] Stream → bar builder (1m base, rolled up to 5m/15m/1h) → `bars` table; history backfill
- [ ] Live watchlist over SSE; reconnect and gap backfill on restart
**Done when:** watchlist prices update live during market hours and survive a restart without gaps.

### T3 — Strategy engine and replay
- [ ] `Strategy` protocol, registry, indicator library with unit tests
- [ ] Engine running on `BarSource` (live + replay); signals persisted
- [ ] Replay page: signals over a date range on the chart
- [ ] Port **your first algorithm** and validate it in replay
**Done when:** replay of your algorithm over a month gives the signals you expect, and the same rule then fires live.

### T4 — Rules and suggestions
- [ ] Rules CRUD in the UI (+ YAML import/export)
- [ ] Suggestion manager: dedupe, cooldown, lifecycle, expiry
- [ ] Position-aware wording (holding vs not, target weights)
**Done when:** a live day produces a sensible, non-repeating suggestion list.

### T5 — Nexus integration
- [ ] Full manifest (section 9), auth tokens, dry-run for confirm commands
- [ ] `NexusNotifier` → `/notify` with buttons; daily summary report
- [ ] Register with the hub (needs hub H2)
**Done when:** a live signal reaches Telegram, Acknowledge from the phone updates the UI, and a quiet day sends nothing.

### T6 — Smarter suggestions
- [ ] Multi-strategy confluence (e.g. require 2 of 3 rules to agree), confidence scoring
- [ ] Risk hints: position sizing from ATR / max % per position, stop-level suggestions
- [ ] Optional: LLM-written *explanation* of a suggestion (never the decision, same principle as the heartbeat)

### T7 — Operations
- [ ] Metrics endpoint (bars/s, evaluation latency, stream lag, notify results), structured logs
- [ ] Data-quality checks (stale stream alarm sent through Nexus `/notify`, missing bars)
- [ ] Backups of the DB; versioned exports of rules and strategies

---

## 11. Decisions needed from you

1. **Market data provider** for T2 (section 7). This also decides how real "real-time" is.
2. **How you'll deliver algorithms:** Python following the `Strategy`
   protocol (recommended), or another format (pseudo-code, Pine Script, a
   spreadsheet) that I translate into it.
3. **Portfolio source:** manual/CSV only, or read-only sync from a broker.
4. **M4.5 portfolio tracker:** fold it into this app (recommended), or keep it separate.
