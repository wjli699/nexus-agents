"""Native Telegram gateway (ROADMAP M4, step 1).

Replaces n8n's Telegram Trigger -> HTTP Request -> Telegram nodes
(workflows/agent-slim.json) with an in-process async long-poller that calls
`dispatch.process_message` directly — no HTTP round-trip to our own /handle.

Authorisation happens here, at the update layer, not by delegating to
routers/root.py's `_check_owner`: unlike an HTTP caller, a Telegram update
we don't own should never even get a reply, so private-chat + owner-id are
checked before any agent logic runs (same fail-closed policy as `/handle`,
applied one layer up). Only the sender id is ever logged, never message text.

Replies are plain text (no parse_mode) unless an app marks its text
`format: html` (contract C1, app/richtext.py): a stray "<" or "&" in plain
text must not make Telegram reject the message. If Telegram rejects an
app's HTML, the message is resent as plain text.

Inline buttons (ROADMAP H2): a Reply's buttons are rendered by
app/buttons.py, which stores the action server-side; a tap arrives here as
a `b:` callback, runs through `buttons.press`, and the message is edited to
show the result (and any follow-up buttons). Other callback prefixes can
still be registered with `@gateway.callback(prefix)`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

import httpx

from datetime import date

from . import apps, buttons, dispatch, hubctx, richtext
from .notify import SEND_RETRY_DELAYS, post_telegram
from .adapter import Caller, Reply

log = logging.getLogger(__name__)

_API = "https://api.telegram.org/bot{token}/{method}"
_POLL_TIMEOUT = 30  # seconds; Telegram long-poll wait
_RETRY_DELAY = 5  # seconds; backoff after a getUpdates network error
_MAX_LEN = 4096

CommandHandler = Callable[[int, str], Awaitable[None]]
# (chat_id, message_id, callback_data) -> None
CallbackHandler = Callable[[int, Optional[int], str], Awaitable[None]]


class TelegramGateway:
    def __init__(self, token: str, owner_id: int):
        self._token = token
        self._owner_id = owner_id
        self._client = httpx.AsyncClient(timeout=_POLL_TIMEOUT + 10)
        self._offset: Optional[int] = None
        self._commands: dict[str, CommandHandler] = {}
        self._callbacks: dict[str, CallbackHandler] = {}
        self._retry_delays = SEND_RETRY_DELAYS

    def command(self, name: str) -> Callable[[CommandHandler], CommandHandler]:
        def deco(fn: CommandHandler) -> CommandHandler:
            self._commands[name] = fn
            return fn

        return deco

    def callback(self, prefix: str) -> Callable[[CallbackHandler], CallbackHandler]:
        def deco(fn: CallbackHandler) -> CallbackHandler:
            self._callbacks[prefix] = fn
            return fn

        return deco

    def _url(self, method: str) -> str:
        return _API.format(token=self._token, method=method)

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: Optional[dict] = None,
        parse_mode: Optional[str] = None,
    ) -> None:
        text, parse_mode = _fit(text, parse_mode)
        payload: dict = {"chat_id": chat_id, "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        url = self._url("sendMessage")
        resp = await self._post_with_plain_fallback(url, payload, text)
        if resp.status_code == 400 and reply_markup:
            # One bad button (e.g. a localhost URL) fails the whole message.
            log.warning("sendMessage rejected the keyboard, resending without it")
            payload.pop("reply_markup")
            resp = await post_telegram(self._client, url, payload, self._retry_delays)
        if resp.status_code != 200:
            log.warning("sendMessage failed: %s %s", resp.status_code, resp.text)

    async def send_reply(self, chat_id: int, reply: Reply) -> None:
        markup = await buttons.render_keyboard(reply, hubctx.get().buttons)
        await self.send_message(chat_id, reply.text, markup,
                                parse_mode=richtext.parse_mode(reply.format))

    async def _post_with_plain_fallback(self, url: str, payload: dict, text: str):
        resp = await post_telegram(self._client, url, payload, self._retry_delays)
        if resp.status_code == 400 and payload.get("parse_mode"):
            # Telegram couldn't parse the app's HTML: deliver it as plain text.
            log.warning("telegram rejected %s text, resending as plain: %s",
                        payload["parse_mode"], resp.text[:200])
            payload.pop("parse_mode")
            payload["text"] = _clip(richtext.to_plain(text))
            resp = await post_telegram(self._client, url, payload, self._retry_delays)
        return resp

    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Optional[dict] = None,
        parse_mode: Optional[str] = None,
    ) -> None:
        text, parse_mode = _fit(text, parse_mode)
        payload: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        resp = await self._post_with_plain_fallback(self._url("editMessageText"), payload, text)
        if resp.status_code != 200:
            log.warning("editMessageText failed: %s %s", resp.status_code, resp.text)

    async def answer_callback(self, callback_query_id: str, text: Optional[str] = None) -> None:
        payload: dict = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        await post_telegram(self._client, self._url("answerCallbackQuery"), payload,
                            self._retry_delays)

    async def _delete_webhook(self) -> None:
        # Cutover gotcha (ROADMAP M4): a bot token has exactly one consumer —
        # getUpdates 409s forever if n8n's Telegram Trigger webhook is still
        # registered. Idempotent, safe to call even if no webhook is set.
        resp = await self._client.post(self._url("deleteWebhook"))
        if resp.status_code != 200:
            log.warning("deleteWebhook failed: %s %s", resp.status_code, resp.text)

    async def _get_updates(self) -> list[dict]:
        params: dict = {
            "timeout": _POLL_TIMEOUT,
            "allowed_updates": ["message", "callback_query"],
        }
        if self._offset is not None:
            params["offset"] = self._offset
        resp = await self._client.get(self._url("getUpdates"), params=params)
        resp.raise_for_status()
        return resp.json().get("result", [])

    def _authorised(self, user_id: Optional[int], chat_type: Optional[str]) -> bool:
        if chat_type != "private":
            return False
        if not self._owner_id:
            return True
        return user_id == self._owner_id

    async def _handle_message(self, message: dict) -> None:
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        user_id = sender.get("id")
        if not self._authorised(user_id, chat.get("type")):
            log.warning("rejected telegram message from user %s", user_id)
            return
        text = message.get("text")
        if not text:
            return
        chat_id = chat["id"]
        command = text.split()[0].lstrip("/").split("@")[0] if text.startswith("/") else None
        handler = self._commands.get(command) if command else None
        if handler:
            await handler(chat_id, text)
            return
        reply = await dispatch.process_message(text, Caller(user=str(user_id), channel="telegram"))
        await self.send_reply(chat_id, reply)

    async def _handle_callback(self, callback_query: dict) -> None:
        sender = callback_query.get("from") or {}
        user_id = sender.get("id")
        message = callback_query.get("message") or {}
        chat = message.get("chat") or {}
        if not self._authorised(user_id, chat.get("type")):
            log.warning("rejected telegram callback from user %s", user_id)
            await self.answer_callback(callback_query["id"])
            return
        data = callback_query.get("data") or ""
        if data.startswith("b:"):
            await self.answer_callback(callback_query["id"])
            await self._on_button(chat.get("id"), message, data, user_id)
            return
        handler = self._callbacks.get(data.split(":")[0])
        if handler:
            await handler(chat.get("id"), message.get("message_id"), data)
        await self.answer_callback(callback_query["id"])

    async def _on_button(self, chat_id: int, message: dict, data: str, user_id) -> None:
        """Run a hub button and edit the message: original text + result,
        with the result's own buttons (or none, so it can't be re-tapped)."""
        result = await buttons.press(
            data, apps.get_instance() or apps.Registry([]), hubctx.get().buttons,
            Caller(user=str(user_id), channel="telegram"), date.today(),
        )
        # Telegram hands back the original as plain text (formatting dropped).
        original = message.get("text") or ""
        room = _MAX_LEN - len(result.text) - 4
        if len(original) > room:  # keep the result whole; trim the original
            original = original[: max(room - 1, 0)] + "…"
        if result.format == richtext.HTML:
            original = richtext.escape(original)
        text = f"{original}\n\n→ {result.text}" if original else result.text
        markup = await buttons.render_keyboard(result, hubctx.get().buttons)
        await self.edit_message(chat_id, message.get("message_id"), text, markup,
                                parse_mode=richtext.parse_mode(result.format))

    async def run(self) -> None:
        await self._delete_webhook()
        log.info("telegram gateway: long-polling started")
        while True:
            try:
                updates = await self._get_updates()
            except asyncio.CancelledError:
                raise
            except httpx.HTTPError:
                log.warning("getUpdates failed, retrying in %ss", _RETRY_DELAY, exc_info=True)
                await asyncio.sleep(_RETRY_DELAY)
                continue
            for update in updates:
                self._offset = update["update_id"] + 1
                try:
                    if "message" in update:
                        await self._handle_message(update["message"])
                    elif "callback_query" in update:
                        await self._handle_callback(update["callback_query"])
                except asyncio.CancelledError:
                    raise
                except httpx.HTTPError as exc:
                    # Telegram unreachable even after post_telegram's retries:
                    # the reply is lost, and a traceback adds nothing.
                    log.error("telegram update %s: reply not delivered (%s: %s)",
                              update.get("update_id"), type(exc).__name__, exc)
                except Exception:
                    log.exception("error handling telegram update %s", update.get("update_id"))

    async def aclose(self) -> None:
        await self._client.aclose()


def _fit(text: str, parse_mode: Optional[str]) -> tuple[str, Optional[str]]:
    """Clip to Telegram's limit; overlong HTML goes plain so no tag is cut."""
    if parse_mode and len(text) > _MAX_LEN:
        return _clip(richtext.to_plain(text)), None
    return _clip(text), parse_mode


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_LEN else text[: _MAX_LEN - 1] + "…"
