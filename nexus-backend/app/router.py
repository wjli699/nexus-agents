"""Top-level router: which agent or app does this message belong to?

Two stages, both local Ollama:

1. `classify(message, apps)` picks a destination: a built-in agent
   (family) or a registered app, described to the model by its
   manifest `description` and `router_examples`.
2. `pick_command(message, manifest)` picks one of that app's visible
   (non-hidden) commands and extracts raw args. The caller types them with
   app/args.py: tickers are upper-cased, `date` args are resolved by
   app/dates.py — the model only copies the user's date words.

Slash commands (app/slash.py) never reach this module.
"""

from __future__ import annotations

from typing import Optional, Sequence

from . import llm
from .manifest import Manifest

AGENTS = {"family"}

_BUILTIN_LINES = (
    "- family: household events, appointments, birthdays, dates, "
    "reminders, to-dos, chores\n"
)

# Without a way out, the model must pick a real destination, and off-topic
# messages ("sing me a song") became family tasks.
_UNKNOWN_LINE = "- unknown: anything none of the above covers (small talk, other topics)\n"

ROUTE_PROMPT = (
    "Route this message to one agent. Reply JSON only, no other text: "
    '{{"agent": "{choices}"}}.\n'
    "{lines}"
    "Message: {message}"
)

COMMAND_PROMPT = (
    "The user is talking to the app \"{app}\" ({description}). Pick the one "
    "command that answers the message and extract its arguments. Reply JSON "
    'only, no other text: {{"command": "<name>", "args": {{...}}}}. '
    'If no command fits, reply {{"command": null}}.\n'
    "For date arguments copy the user's own words (e.g. \"next friday\"); "
    "never compute a date. Leave out optional arguments the message doesn't give.\n"
    "Commands:\n{commands}"
    "Message: {message}"
)


def _quote_list(items: Sequence[str], limit: int = 5) -> str:
    return "; ".join(f'"{x}"' for x in list(items)[:limit])


def _app_line(m: Manifest) -> str:
    ex = _quote_list(m.router_examples)
    return f"- {m.name}: {m.description}" + (f" e.g. {ex}" if ex else "") + "\n"


def route_prompt(message: str, apps: Sequence[Manifest] = ()) -> str:
    names = sorted(AGENTS) + [m.name for m in apps if m.name not in AGENTS] + ["unknown"]
    lines = (_BUILTIN_LINES + "".join(_app_line(m) for m in apps if m.name not in AGENTS)
             + _UNKNOWN_LINE)
    return ROUTE_PROMPT.format(choices="|".join(names), lines=lines, message=message)


async def classify(message: str, apps: Sequence[Manifest] = ()) -> str:
    """Return a built-in agent name, a registered app name, or 'unknown'."""
    parsed = await llm.complete_json(route_prompt(message, apps)) or {}
    dest = parsed.get("agent")
    valid = AGENTS | {m.name for m in apps}
    return dest if isinstance(dest, str) and dest in valid else "unknown"


def _arg_desc(m: Manifest, cmd_name: str) -> str:
    cmd = m.commands[cmd_name]
    parts = []
    for a in cmd.args.values():
        t = f"one of {'|'.join(a.values)}" if a.type == "enum" else a.type
        parts.append(f"{a.name}: {t}{'' if a.required else ', optional'}")
    return ", ".join(parts)


def command_prompt(message: str, m: Manifest) -> str:
    lines = []
    for cmd in m.visible_commands():
        ex = _quote_list(cmd.examples, 3)
        lines.append(
            f"- {cmd.name}({_arg_desc(m, cmd.name)}): {cmd.description}"
            + (f" e.g. {ex}" if ex else "") + "\n"
        )
    return COMMAND_PROMPT.format(app=m.display_name, description=m.description,
                                 commands="".join(lines), message=message)


async def pick_command(message: str, m: Manifest) -> Optional[tuple[str, dict]]:
    """→ (visible command name, raw args) or None if nothing fits."""
    parsed = await llm.complete_json(command_prompt(message, m)) or {}
    name = parsed.get("command")
    cmd = m.commands.get(name) if isinstance(name, str) else None
    if cmd is None or cmd.hidden:
        return None
    args = parsed.get("args")
    return cmd.name, args if isinstance(args, dict) else {}
