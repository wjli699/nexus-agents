"""Deterministic slash commands: no LLM, instant.

Hub commands: /help (/start), /status, /reload.

Everything else is generic: `/<command> [args]` runs the visible command of
that name on whichever registered app declares it. `slash_aliases` in
config/apps.yaml maps short forms (e.g. `t: ticker`, `perf: performance`).
If two apps declare the same name, `/<app>:<command>` picks one.

`slash_fallback` in config/apps.yaml names a command that an otherwise
unknown bare `/<word>` runs with the word as its argument (e.g.
`slash_fallback: ticker` makes `/tsla` = `/ticker tsla`). Real commands and
aliases always win; if the word isn't a valid argument (say, not a ticker)
the reply is the usual "Unknown command".

Args: `key=value` tokens fill by name; bare tokens fill the command's args
in declared order, the last arg taking the rest of the line — so
`/t nvda` → ticker=NVDA and `/remind next friday` → a date arg of
"next friday" (resolved by app/dates.py).
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Optional

from . import adapter, scheduler
from .adapter import Caller, Reply
from .apps import AppEntry, Registry
from .args import ArgError, coerce_args
from .manifest import Command

HUB_COMMANDS = {"help", "start", "status", "reload"}

BUILTIN_HELP = (
    "Ask in plain words, e.g. \"AAPL price\" or \"add task renew passport "
    "next week\".\n\n/status: hub and app health\n/help: this list"
)


def _split(text: str) -> tuple[str, list[str]]:
    tokens = text.strip()[1:].split()
    head = tokens[0].split("@")[0].lower() if tokens else ""
    return head, tokens[1:]


def _resolve(registry: Registry, head: str) -> tuple[Optional[tuple[AppEntry, Command]], str]:
    if ":" in head:
        app_name, cmd_name = head.split(":", 1)
        entry = registry.get(app_name)
        if entry is None or entry.manifest is None:
            return None, f"No app called {app_name!r} is available. /status shows what's connected."
        cmd = entry.manifest.commands.get(registry.slash_aliases.get(cmd_name, cmd_name))
        if cmd is None or cmd.hidden:
            return None, f"{entry.display_name} has no /{cmd_name}. /help lists commands."
        return (entry, cmd), ""
    name = registry.slash_aliases.get(head, head)
    matches = [
        (e, e.manifest.commands[name]) for e in registry.ready()
        if name in e.manifest.commands and not e.manifest.commands[name].hidden
    ]
    if not matches:
        return None, f"Unknown command /{head}. /help lists commands."
    if len(matches) > 1:
        opts = " or ".join(f"/{e.name}:{name}" for e, _ in matches)
        return None, f"/{head} is offered by more than one app; use {opts}."
    return matches[0], ""


def _raw_args(cmd: Command, tokens: list[str]) -> dict:
    named: dict = {}
    positional: list[str] = []
    for tok in tokens:
        key, sep, val = tok.partition("=")
        if sep and key in cmd.args:
            named[key] = val
        else:
            positional.append(tok)
    free = [n for n in cmd.args if n not in named]
    if positional and not free:
        raise ArgError(f"Too many arguments. Usage: {cmd.usage()}")
    for i, name in enumerate(free):
        if i >= len(positional):
            break
        last = i == len(free) - 1
        named[name] = " ".join(positional[i:]) if last else positional[i]
    return named


async def handle(text: str, registry: Optional[Registry], caller: Caller, today: date) -> Reply:
    head, tokens = _split(text)
    if head in ("help", "start"):
        return Reply(help_text(registry))
    if head == "status":
        return Reply(await status_text(registry))
    if head == "reload":
        if registry is None:
            return Reply("No apps are configured.")
        await registry.reload()
        return Reply(await status_text(registry))
    if registry is None:
        return Reply(f"Unknown command /{head}. /help lists commands.")
    found, err = _resolve(registry, head)
    if found is None:
        return await _fallback(registry, head, tokens, caller, today, err)
    entry, cmd = found
    try:
        args = coerce_args(cmd, _raw_args(cmd, tokens), today, strict=True)
    except ArgError as exc:
        return Reply(str(exc))
    return await adapter.run(registry, entry, cmd, args, caller)


async def _fallback(registry: Registry, head: str, tokens: list[str], caller: Caller,
                    today: date, err: str) -> Reply:
    """`/<word>` with no args and no matching command → the fallback command."""
    if not registry.slash_fallback or tokens or not head or ":" in head:
        return Reply(err)
    found, _ = _resolve(registry, registry.slash_fallback)
    if found is None:
        return Reply(err)
    entry, cmd = found
    try:
        args = coerce_args(cmd, _raw_args(cmd, [head]), today, strict=True)
    except ArgError:
        return Reply(err)
    return await adapter.run(registry, entry, cmd, args, caller)


def app_help(entry: AppEntry) -> str:
    if entry.manifest is None:
        return f"{entry.display_name}: unavailable"
    lines = [f"{entry.display_name}:"]
    for cmd in entry.manifest.visible_commands():
        lines.append(f"{cmd.usage()}: {cmd.description}" if cmd.description else cmd.usage())
    return "\n".join(lines)


def help_text(registry: Optional[Registry]) -> str:
    parts = [BUILTIN_HELP]
    if registry is not None:
        parts += [app_help(e) for e in registry.entries.values()]
        if registry.slash_aliases:
            parts.append("Shortcuts: " + ", ".join(
                f"/{k} = /{v}" for k, v in sorted(registry.slash_aliases.items())))
        if registry.slash_fallback:
            parts.append(f"Any other /<word> runs /{registry.slash_fallback} <word>.")
    return "\n\n".join(parts)


def _issue_str(issue) -> str:
    if isinstance(issue, dict):
        return str(issue.get("message") or issue.get("code") or issue)
    return str(issue)


async def status_lines(registry: Optional[Registry]) -> list[dict]:
    """Per-app health, for /status and GET /apps."""
    if registry is None:
        return []
    entries = list(registry.entries.values())
    healths = await asyncio.gather(*(adapter.fetch_health(registry, e) for e in entries))
    out = []
    for e, h in zip(entries, healths):
        issues = h.get("issues") if isinstance(h.get("issues"), list) else []
        out.append({
            "name": e.name,
            "display_name": e.display_name,
            "version": (e.manifest.version if e.manifest else None) or h.get("version"),
            "status": h.get("status", "unknown"),
            "issues": [_issue_str(i) for i in issues],
            "manifest_error": e.error,
            "commands": sorted(e.manifest.commands) if e.manifest else [],
            "reports": sorted(e.manifest.reports) if e.manifest else [],
        })
    return out


async def status_text(registry: Optional[Registry]) -> str:
    sched = scheduler.get_instance()
    jobs = sched.status() if sched else []
    lines = [f"Hub: ok · scheduler {len(jobs)} job(s), "
             f"{sum(j['enabled'] for j in jobs)} enabled"]
    failing = [j["name"] for j in jobs if j["consecutive_failures"]]
    if failing:
        lines.append("  failing: " + ", ".join(failing))
    for s in await status_lines(registry):
        ver = f" {s['version']}" if s["version"] else ""
        lines.append(f"{s['display_name']}{ver}: {s['status']}")
        for issue in s["issues"]:
            lines.append(f"  ⚠️ {issue}")
        if s["manifest_error"]:
            lines.append(f"  manifest: {s['manifest_error']}")
    if registry is None or not registry.entries:
        lines.append("No apps registered (config/apps.yaml).")
    return "\n".join(lines)
