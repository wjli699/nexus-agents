"""Outbound messages to the owner (scheduler alerts, and later app pushes).

Sending is independent of *receiving*: Telegram's sendMessage works while
n8n still owns the bot's webhook, so the scheduler can deliver alerts
without the native gateway (app/telegram.py) being switched on. Only
getUpdates / setWebhook compete for the token; sendMessage never does.
"""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

from .config import get_settings

log = logging.getLogger(__name__)

_SEND_URL = "https://api.telegram.org/bot{token}/sendMessage"
_MAX_LEN = 4096  # Telegram's hard limit per message


class Notifier(Protocol):
    async def send(self, text: str) -> None: ...


class LogNotifier:
    """Fallback when no Telegram token/owner is configured: log, don't drop."""

    async def send(self, text: str) -> None:
        log.warning("notify (no Telegram configured): %s", text)


class TelegramNotifier:
    def __init__(self, token: str, chat_id: int, timeout: float = 10.0):
        self._url = _SEND_URL.format(token=token)
        self._chat_id = chat_id
        self._timeout = timeout

    async def send(self, text: str) -> None:
        body = {"chat_id": self._chat_id, "text": _truncate(text)}
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(self._url, json=body)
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
