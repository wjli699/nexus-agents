"""Shared message dispatch: message → Reply (text + optional buttons).

Used in-process by the native Telegram gateway (telegram.py) and over HTTP
by `POST /handle` (n8n, curl, tests).

    /slash …          → app/slash.py, no LLM
    anything else     → router stage 1: built-in agent or registered app
      built-in agent  → its own handler (stock, family)
      app             → router stage 2 (command + raw args) → typed args
                        → adapter (preview first if the command is `confirm`)
"""

from __future__ import annotations

import logging
from datetime import date

from . import adapter, apps, slash
from . import router as agent_router
from .adapter import Caller, Reply
from .agents import family as family_agent
from .agents import stock as stock_agent
from .args import ArgError, coerce_args

log = logging.getLogger(__name__)

UNKNOWN = (
    "I can help with stocks (prices, watchlist) or family (events, to-dos). "
    'Try "AAPL price" or "add task ...". /help lists everything.'
)


async def process_message(message: str, caller: Caller = Caller()) -> Reply:
    registry = apps.get_instance()
    if registry is not None:
        await registry.refresh_missing()
    today = date.today()

    if message.strip().startswith("/"):
        return await slash.handle(message, registry, caller, today)

    manifests = [e.manifest for e in registry.ready()] if registry else []
    dest = await agent_router.classify(message, manifests)
    if dest == "stock":
        return Reply(await stock_agent.handle(message))
    if dest == "family":
        return Reply(await family_agent.handle(message))

    entry = registry.get(dest) if registry else None
    if entry is None or entry.manifest is None:
        return Reply(UNKNOWN)
    picked = await agent_router.pick_command(message, entry.manifest)
    if picked is None:
        return Reply(slash.app_help(entry))
    cmd = entry.manifest.commands[picked[0]]
    try:
        args = coerce_args(cmd, picked[1], today)
    except ArgError as exc:
        return Reply(str(exc))
    log.info("dispatch: %s.%s", entry.name, cmd.name)
    return await adapter.run(registry, entry, cmd, args, caller)
