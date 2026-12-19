"""Typed argument coercion for app commands (contract v0.1, arg types).

Whatever produced the raw values (the LLM, a slash command, a stored
button), they pass through `coerce_args` before the hub calls an app:

- `ticker` is upper-cased and checked against a plain symbol pattern
- `date` is resolved by app/dates.py (deterministic), never by the model
- `enum` must be one of the declared values

`strict=True` (buttons) also rejects args the command doesn't declare;
lenient mode (LLM output) drops them, since models invent extras.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from . import dates
from .manifest import ArgSpec, Command

_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_MAX_STRING = 500
_TRUE = {"true", "yes", "y", "1", "on"}
_FALSE = {"false", "no", "n", "0", "off"}


class ArgError(ValueError):
    """Message is shown to the user as is."""


def _coerce(spec: ArgSpec, val: Any, today: date) -> Any:
    t = spec.type
    if t == "ticker":
        sym = str(val).strip().lstrip("$").upper()
        if not _TICKER.match(sym):
            raise ArgError(f"{val!r} doesn't look like a ticker.")
        return sym
    if t == "integer":
        if isinstance(val, bool):
            raise ArgError(f"{spec.name} must be a whole number.")
        try:
            f = float(str(val).strip())
        except ValueError as exc:
            raise ArgError(f"{spec.name} must be a whole number, got {val!r}.") from exc
        if not f.is_integer():
            raise ArgError(f"{spec.name} must be a whole number, got {val!r}.")
        return int(f)
    if t == "number":
        if isinstance(val, bool):
            raise ArgError(f"{spec.name} must be a number.")
        try:
            return float(str(val).strip().rstrip("%"))
        except ValueError as exc:
            raise ArgError(f"{spec.name} must be a number, got {val!r}.") from exc
    if t == "boolean":
        if isinstance(val, bool):
            return val
        s = str(val).strip().lower()
        if s in _TRUE:
            return True
        if s in _FALSE:
            return False
        raise ArgError(f"{spec.name} must be yes or no, got {val!r}.")
    if t == "date":
        resolved = dates.resolve(str(val), today)
        if resolved is None:
            raise ArgError(f"I couldn't read the date {val!r}. Try YYYY-MM-DD.")
        return resolved.isoformat()
    if t == "enum":
        s = str(val).strip().lower()
        for v in spec.values:
            if s == v.lower():
                return v
        raise ArgError(f"{spec.name} must be one of: {', '.join(spec.values)}.")
    s = str(val).strip()
    if len(s) > _MAX_STRING:
        raise ArgError(f"{spec.name} is too long.")
    return s


def coerce_args(cmd: Command, raw: dict | None, today: date, *, strict: bool = False) -> dict:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ArgError("arguments must be an object")
    unknown = set(raw) - set(cmd.args)
    if unknown and strict:
        raise ArgError(f"/{cmd.name} doesn't take {', '.join(sorted(unknown))}.")
    out: dict = {}
    for name, spec in cmd.args.items():
        val = raw.get(name)
        if val is None or (isinstance(val, str) and not val.strip()):
            if spec.required:
                raise ArgError(f"/{cmd.name} needs {spec.name}. Usage: {cmd.usage()}")
            continue
        out[name] = _coerce(spec, val, today)
    return out
