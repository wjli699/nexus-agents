"""Inline buttons for app replies and pushes (ROADMAP H2).

Telegram's callback_data holds at most 64 bytes, so a button never carries
its command. The hub stores (app, command, args) server-side under a short
random id and sends `b:<id>` (`b:<id>:c` / `b:<id>:x` for Confirm/Cancel).
On a tap, `press()`:

1. loads the stored action (expired or already-used → "expired")
2. re-checks that the *same* app still declares the command (hidden is fine)
3. re-coerces the args strictly
4. calls it through the adapter

Nothing in callback_data is trusted beyond being a lookup key, so a forged
or replayed callback can't reach another app or an undeclared command.
"""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Protocol

from . import adapter
from .adapter import Button, Caller, Reply
from .apps import Registry
from .args import ArgError, coerce_args

log = logging.getLogger(__name__)

COMMAND_TTL = timedelta(days=7)
CONFIRM_TTL = timedelta(minutes=10)


@dataclass
class ButtonAction:
    app: str
    command: str
    args: dict
    kind: str = "command"  # command | confirm
    idempotency_key: Optional[str] = None
    expires_at: Optional[datetime] = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    return secrets.token_urlsafe(9)  # 12 chars; "b:" + id + ":c" = 16 bytes


class ButtonStore(Protocol):
    async def put(self, action: ButtonAction) -> str: ...

    async def take(self, action_id: str, *, consume: bool) -> Optional[ButtonAction]:
        """The live action, or None. consume=True marks it used (once only)."""
        ...


class MemoryButtonStore:
    """For tests and for running without Postgres. Lost on restart."""

    def __init__(self, now=_utcnow):
        self._items: dict[str, tuple[ButtonAction, bool]] = {}
        self._now = now

    async def put(self, action: ButtonAction) -> str:
        action_id = _new_id()
        self._items[action_id] = (action, False)
        return action_id

    async def take(self, action_id: str, *, consume: bool) -> Optional[ButtonAction]:
        item = self._items.get(action_id)
        if item is None:
            return None
        action, used = item
        if used or (action.expires_at and action.expires_at <= self._now()):
            return None
        if consume:
            self._items[action_id] = (action, True)
        return action


class PgButtonStore:
    """Table hub_button_actions (sql/init.sql). Survives restarts, so a
    button on a pushed message still works the next morning."""

    def __init__(self, get_pool):
        self._get_pool = get_pool

    async def put(self, action: ButtonAction) -> str:
        action_id = _new_id()
        await self._get_pool().execute(
            "INSERT INTO hub_button_actions (id, app, command, args, kind, idempotency_key, expires_at)"
            " VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)",
            action_id, action.app, action.command, json.dumps(action.args), action.kind,
            action.idempotency_key, action.expires_at,
        )
        return action_id

    async def take(self, action_id: str, *, consume: bool) -> Optional[ButtonAction]:
        cols = "app, command, args, kind, idempotency_key, expires_at"
        if consume:
            sql = (f"UPDATE hub_button_actions SET used_at = NOW() WHERE id = $1"
                   f" AND used_at IS NULL AND expires_at > NOW() RETURNING {cols}")
        else:
            sql = (f"SELECT {cols} FROM hub_button_actions WHERE id = $1"
                   f" AND used_at IS NULL AND expires_at > NOW()")
        rows = await self._get_pool().fetch(sql, action_id)
        if not rows:
            return None
        r = rows[0]
        args = r["args"]
        return ButtonAction(
            app=r["app"], command=r["command"],
            args=json.loads(args) if isinstance(args, str) else dict(args or {}),
            kind=r["kind"], idempotency_key=r["idempotency_key"], expires_at=r["expires_at"],
        )


def _rows(buttons: list[dict], per_row: int = 2) -> list[list[dict]]:
    return [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]


async def render_keyboard(reply: Reply, store: ButtonStore) -> Optional[dict]:
    """Reply → Telegram reply_markup (or None). Stores command actions."""
    now = _utcnow()
    if reply.confirm and reply.app:
        command, args = reply.confirm
        action_id = await store.put(ButtonAction(
            app=reply.app, command=command, args=args, kind="confirm",
            idempotency_key=str(uuid.uuid4()), expires_at=now + CONFIRM_TTL,
        ))
        return {"inline_keyboard": [[
            {"text": "Confirm", "callback_data": f"b:{action_id}:c"},
            {"text": "Cancel", "callback_data": f"b:{action_id}:x"},
        ]]}
    out: list[dict] = []
    for b in reply.buttons:
        if b.url:
            out.append({"text": b.label, "url": b.url})
        elif b.command and reply.app:
            action_id = await store.put(ButtonAction(
                app=reply.app, command=b.command, args=b.args, expires_at=now + COMMAND_TTL,
            ))
            out.append({"text": b.label, "callback_data": f"b:{action_id}"})
    return {"inline_keyboard": _rows(out)} if out else None


def parse_callback(data: str) -> Optional[tuple[str, str]]:
    """'b:<id>' → (id, 'run'); 'b:<id>:c' → confirm; 'b:<id>:x' → cancel."""
    parts = data.split(":")
    if len(parts) == 2 and parts[0] == "b" and parts[1]:
        return parts[1], "run"
    if len(parts) == 3 and parts[0] == "b" and parts[1] and parts[2] in ("c", "x"):
        return parts[1], {"c": "confirm", "x": "cancel"}[parts[2]]
    return None


async def press(
    data: str, registry: Registry, store: ButtonStore, caller: Caller, today: date,
) -> Reply:
    parsed = parse_callback(data)
    if parsed is None:
        return Reply("That button isn't recognised.")
    action_id, op = parsed
    action = await store.take(action_id, consume=op in ("confirm", "cancel"))
    if action is None:
        return Reply("This button has expired.")
    if (op == "run") != (action.kind == "command"):
        log.warning("button %s: op %s doesn't match kind %s", action_id, op, action.kind)
        return Reply("That button isn't recognised.")
    if op == "cancel":
        return Reply("Cancelled.")

    entry = registry.get(action.app)
    if entry is None or entry.manifest is None:
        return Reply(f"{action.app} is unavailable right now.")
    cmd = entry.manifest.commands.get(action.command)
    if cmd is None:
        log.warning("button %s: %s no longer declares %s", action_id, action.app, action.command)
        return Reply(f"{entry.display_name} no longer offers that action.")
    try:
        args = coerce_args(cmd, action.args, today, strict=True)
    except ArgError as exc:
        return Reply(str(exc))
    if op == "confirm":
        return await adapter.call_command(registry, entry, cmd, args, caller,
                                          idempotency_key=action.idempotency_key)
    return await adapter.run(registry, entry, cmd, args, caller)


__all__ = ["Button", "ButtonAction", "ButtonStore", "MemoryButtonStore", "PgButtonStore",
           "render_keyboard", "parse_callback", "press"]
