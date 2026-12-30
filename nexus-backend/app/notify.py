"""Outbound messages to the owner (scheduler alerts, app pushes).

Sending is independent of *receiving*: Telegram's sendMessage works while
n8n still owns the bot's webhook, so the scheduler and `POST /notify` can
deliver without the native gateway (app/telegram.py) being switched on.
Only getUpdates / setWebhook compete for the token; sendMessage never does.
(Button *taps* do need the gateway: n8n's trigger doesn't take callbacks.)

Also here: the audit/dedup/rate-limit log behind `POST /notify`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol

import httpx

from . import richtext
from .config import get_settings

log = logging.getLogger(__name__)

_SEND_URL = "https://api.telegram.org/bot{token}/sendMessage"
_MAX_LEN = 4096  # Telegram's hard limit per message

# Pauses between attempts when the connection to Telegram can't be opened.
SEND_RETRY_DELAYS: tuple[float, ...] = (1.0, 3.0)
# Errors raised before any byte of the request left: Telegram never saw it,
# so retrying can't deliver a message twice. Errors after sending (read
# timeout, dropped response) are not retried; the message may have arrived.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout)


async def post_telegram(client, url: str, payload: dict,
                        delays: tuple[float, ...] = SEND_RETRY_DELAYS) -> httpx.Response:
    """POST to the Bot API, retrying only failures that never reached Telegram.

    Used by both senders (gateway replies and TelegramNotifier). Raises the
    last connect error when every attempt fails. Never logs the URL: it
    contains the bot token.
    """
    for delay in (*delays, None):
        try:
            return await client.post(url, json=payload)
        except _NOT_SENT as exc:
            if delay is None:
                raise
            log.warning("Telegram connect failed (%s), retrying in %ss", type(exc).__name__, delay)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


class Notifier(Protocol):
    async def send(self, text: str, reply_markup: Optional[dict] = None,
                   parse_mode: Optional[str] = None) -> None: ...


class LogNotifier:
    """Fallback when no Telegram token/owner is configured: log, don't drop."""

    async def send(self, text: str, reply_markup: Optional[dict] = None,
                   parse_mode: Optional[str] = None) -> None:
        log.warning("notify (no Telegram configured): %s", text)


class TelegramNotifier:
    def __init__(self, token: str, chat_id: int, timeout: float = 10.0,
                 transport: Optional[httpx.AsyncBaseTransport] = None,
                 retry_delays: tuple[float, ...] = SEND_RETRY_DELAYS):
        self._url = _SEND_URL.format(token=token)
        self._chat_id = chat_id
        self._timeout = timeout
        self._transport = transport
        self._retry_delays = retry_delays

    async def send(self, text: str, reply_markup: Optional[dict] = None,
                   parse_mode: Optional[str] = None) -> None:
        if parse_mode and len(text) > _MAX_LEN:  # never cut through a tag
            text, parse_mode = richtext.to_plain(text), None
        body: dict = {"chat_id": self._chat_id, "text": _truncate(text)}
        if parse_mode:
            body["parse_mode"] = parse_mode
        if reply_markup:
            body["reply_markup"] = reply_markup
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await post_telegram(client, self._url, body, self._retry_delays)
            if resp.status_code == 400 and parse_mode:
                # Telegram couldn't parse the app's HTML: send it as plain text.
                log.warning("sendMessage rejected %s text, resending as plain: %s",
                            parse_mode, resp.text[:200])
                body.pop("parse_mode")
                body["text"] = _truncate(richtext.to_plain(text))
                resp = await post_telegram(client, self._url, body, self._retry_delays)
            if resp.status_code == 400 and reply_markup:
                # Telegram rejects the whole message over one bad button
                # (e.g. a localhost URL). Deliver the text rather than nothing.
                log.warning("sendMessage rejected the keyboard, resending without it: %s",
                            resp.text[:200])
                body.pop("reply_markup")
                resp = await post_telegram(client, self._url, body, self._retry_delays)
        if resp.status_code != 200:
            # Never log the URL: it contains the bot token.
            raise RuntimeError(f"Telegram sendMessage failed: HTTP {resp.status_code}")


def _truncate(text: str) -> str:
    return text if len(text) <= _MAX_LEN else text[: _MAX_LEN - 1] + "…"


def default_notifier() -> Notifier:
    """Telegram if a token and owner are configured, otherwise the log.

    A private chat's chat_id equals the user's id, so the owner id doubles
    as the destination.
    """
    s = get_settings()
    if s.telegram_bot_token and s.telegram_owner_id:
        return TelegramNotifier(s.telegram_bot_token, s.telegram_owner_id)
    return LogNotifier()


# --- /notify audit log ---------------------------------------------------------

DEDUP_WINDOW = timedelta(hours=24)
RATE_WINDOW = timedelta(hours=1)


@dataclass
class NotifyRecord:
    app: str
    priority: str
    dedup_key: Optional[str]
    status: str  # sent | duplicate | rate_limited | failed
    text_len: int
    buttons: int = 0
    error: Optional[str] = None
    created_at: Optional[datetime] = None


class NotifyLog(Protocol):
    async def is_duplicate(self, app: str, dedup_key: str, since: datetime) -> bool: ...
    async def sent_since(self, app: str, since: datetime) -> int: ...
    async def record(self, rec: NotifyRecord) -> None: ...


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MemoryNotifyLog:
    def __init__(self, now=_utcnow):
        self.records: list[NotifyRecord] = []
        self._now = now

    async def is_duplicate(self, app: str, dedup_key: str, since: datetime) -> bool:
        return any(r.app == app and r.dedup_key == dedup_key and r.status == "sent"
                   and r.created_at >= since for r in self.records)

    async def sent_since(self, app: str, since: datetime) -> int:
        return sum(1 for r in self.records
                   if r.app == app and r.status == "sent" and r.created_at >= since)

    async def record(self, rec: NotifyRecord) -> None:
        rec.created_at = rec.created_at or self._now()
        self.records.append(rec)


class PgNotifyLog:
    """Table hub_notifications (sql/init.sql). Text length only, never the
    text itself: an app's message isn't the hub's to keep."""

    def __init__(self, get_pool):
        self._get_pool = get_pool

    async def is_duplicate(self, app: str, dedup_key: str, since: datetime) -> bool:
        n = await self._get_pool().fetchval(
            "SELECT COUNT(*) FROM hub_notifications WHERE app = $1 AND dedup_key = $2"
            " AND status = 'sent' AND created_at >= $3", app, dedup_key, since)
        return bool(n)

    async def sent_since(self, app: str, since: datetime) -> int:
        return int(await self._get_pool().fetchval(
            "SELECT COUNT(*) FROM hub_notifications WHERE app = $1 AND status = 'sent'"
            " AND created_at >= $2", app, since) or 0)

    async def record(self, rec: NotifyRecord) -> None:
        await self._get_pool().execute(
            "INSERT INTO hub_notifications (app, priority, dedup_key, status, text_len, buttons, error)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7)",
            rec.app, rec.priority, rec.dedup_key, rec.status, rec.text_len, rec.buttons, rec.error)
