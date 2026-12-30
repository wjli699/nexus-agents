"""App hub HTTP surface (ROADMAP H2).

- POST /notify        — an app pushes a message to the owner (contract §7)
- GET  /apps          — registered apps: manifest state + live /health
- POST /apps/reload   — re-read config/apps.yaml and refetch manifests

/notify: per-app bearer token (constant-time compare), 24 h dedup_key,
30/hour/app rate limit, one audit row per request. `priority` is recorded;
both levels send immediately for now (quiet hours come later).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections import defaultdict
from typing import Literal, Optional

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import apps, hubctx, richtext, slash
from ..adapter import Reply, validate_buttons
from ..buttons import render_keyboard
from ..notify import DEDUP_WINDOW, RATE_WINDOW, NotifyRecord, _utcnow

log = logging.getLogger(__name__)

router = APIRouter(tags=["apps"])

RATE_LIMIT_PER_HOUR = 30
_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class NotifyIn(BaseModel):
    app: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=4000)
    priority: Literal["high", "normal"] = "normal"
    dedup_key: Optional[str] = Field(default=None, max_length=200)
    buttons: list = Field(default_factory=list)
    format: Optional[str] = None  # "plain" (default) | "html", contract C1


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _authorised(app_name: str, authorization: Optional[str]) -> bool:
    registry = apps.get_instance()
    entry = registry.get(app_name) if registry else None
    expected = entry.config.notify_token() if entry else ""
    if not expected or not authorization or not authorization.startswith("Bearer "):
        return False
    return hmac.compare_digest(authorization[7:].encode(), expected.encode())


@router.post("/notify", status_code=202)
async def notify(body: NotifyIn, authorization: Optional[str] = Header(default=None)):
    if not _authorised(body.app, authorization):
        log.warning("notify: rejected token for app %r", body.app)
        return _error(401, "unauthorized", "bad or missing notify token for this app")

    ctx = hubctx.get()
    entry = apps.get_instance().get(body.app)
    rec = NotifyRecord(app=body.app, priority=body.priority, dedup_key=body.dedup_key,
                       status="sent", text_len=len(body.text))
    async with _locks[body.app]:  # dedup + rate check + send are one step per app
        now = _utcnow()
        if body.dedup_key and await ctx.notify_log.is_duplicate(
                body.app, body.dedup_key, now - DEDUP_WINDOW):
            rec.status = "duplicate"
            await ctx.notify_log.record(rec)
            return {"status": "duplicate"}
        if await ctx.notify_log.sent_since(body.app, now - RATE_WINDOW) >= RATE_LIMIT_PER_HOUR:
            rec.status = "rate_limited"
            await ctx.notify_log.record(rec)
            return _error(429, "rate_limited",
                          f"more than {RATE_LIMIT_PER_HOUR} notifications in the last hour")

        buttons = validate_buttons(entry.manifest, body.buttons) if entry.manifest else []
        dropped = len(body.buttons) - len(buttons)
        rec.buttons = len(buttons)
        markup = await render_keyboard(Reply(body.text, buttons, app=body.app), ctx.buttons)
        try:
            fmt = richtext.parse_format(body.format)
            if fmt == richtext.HTML:
                await ctx.notifier.send(f"{richtext.escape(entry.display_name)}: {body.text}",
                                        markup, parse_mode=richtext.parse_mode(fmt))
            else:
                await ctx.notifier.send(f"{entry.display_name}: {body.text}", markup)
        except Exception as exc:  # noqa: BLE001 - report, don't 500
            rec.status, rec.error = "failed", f"{type(exc).__name__}: {exc}"[:300]
            await ctx.notify_log.record(rec)
            log.error("notify: delivery failed for %s: %s", body.app, rec.error)
            return _error(502, "delivery_failed", "the hub couldn't deliver the message")
        await ctx.notify_log.record(rec)

    out: dict = {"status": "accepted"}
    if dropped:
        out["dropped_buttons"] = dropped
    return out


@router.get("/apps")
async def list_apps() -> dict:
    return {"apps": await slash.status_lines(apps.get_instance())}


@router.post("/apps/reload")
async def reload_apps() -> dict:
    registry = apps.get_instance()
    if registry is None:
        raise HTTPException(status_code=503, detail="app registry is disabled")
    await registry.reload()
    return {"apps": await slash.status_lines(registry)}
