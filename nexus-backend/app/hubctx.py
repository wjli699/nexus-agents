"""Process-wide hub services shared by the gateway, /notify and the scheduler.

main.py installs the Postgres-backed stores at startup; tests install the
in-memory ones. Before anything is installed, `get()` returns in-memory
stores and the log notifier, so nothing crashes in a bare TestClient.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .buttons import ButtonStore, MemoryButtonStore
from .notify import LogNotifier, MemoryNotifyLog, Notifier, NotifyLog


@dataclass
class HubContext:
    buttons: ButtonStore = field(default_factory=MemoryButtonStore)
    notify_log: NotifyLog = field(default_factory=MemoryNotifyLog)
    notifier: Notifier = field(default_factory=LogNotifier)


_ctx: Optional[HubContext] = None


def set_context(ctx: Optional[HubContext]) -> None:
    global _ctx
    _ctx = ctx


def get() -> HubContext:
    global _ctx
    if _ctx is None:
        _ctx = HubContext()
    return _ctx
