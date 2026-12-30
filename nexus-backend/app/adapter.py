"""Generic command adapter: manifest command + typed args → HTTP call → Reply.

Nothing here knows any particular app. The call is built from the
manifest: `{placeholders}` in the path are filled (URL-encoded) from args,
the remaining args go in the query string (GET/DELETE) or the JSON body
(POST/PUT/PATCH). Every call carries the app's bearer token plus
`X-Nexus-User` / `X-Nexus-Channel`, and gets 10 s.

The adapter never raises for app trouble. Down, slow, 401, 5xx, garbage —
each becomes a one-line Reply the user can act on.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import quote

import httpx

from . import richtext
from .apps import AppEntry, Registry
from .manifest import BODY_METHODS, Command, Manifest

log = logging.getLogger(__name__)

COMMAND_TIMEOUT = 10.0
MAX_TEXT = 3500
MAX_BUTTONS = 6
MAX_LABEL = 64


@dataclass(frozen=True)
class Button:
    label: str
    command: Optional[str] = None
    args: dict = field(default_factory=dict)
    url: Optional[str] = None


@dataclass
class Reply:
    text: str
    buttons: list[Button] = field(default_factory=list)
    app: Optional[str] = None  # which app the command buttons belong to
    # Set for a confirm preview: the command + args the Confirm button runs.
    confirm: Optional[tuple[str, dict]] = None
    format: str = richtext.PLAIN  # "plain" | "html" (contract C1, app/richtext.py)


@dataclass(frozen=True)
class Caller:
    user: str = "0"
    channel: str = "telegram"


def _truncate(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def validate_buttons(manifest: Manifest, raw: Any) -> list[Button]:
    """Keep only well-formed buttons whose command is declared in *this*
    app's manifest (hidden allowed). Anything else is dropped and logged —
    a button can never reach another app or an undeclared command."""
    if not isinstance(raw, list):
        return []
    out: list[Button] = []
    for b in raw:
        if len(out) >= MAX_BUTTONS:
            log.warning("%s: more than %d buttons, extra dropped", manifest.name, MAX_BUTTONS)
            break
        if not isinstance(b, dict) or not isinstance(b.get("label"), str) or not b["label"].strip():
            log.warning("%s: dropped button without a label", manifest.name)
            continue
        label = b["label"].strip()[:MAX_LABEL]
        url, cmd = b.get("url"), b.get("command")
        if isinstance(url, str) and url.startswith(("http://", "https://")) and cmd is None:
            out.append(Button(label=label, url=url))
        elif isinstance(cmd, str) and cmd in manifest.commands and url is None:
            args = b.get("args") or {}
            if isinstance(args, dict):
                out.append(Button(label=label, command=cmd, args=args))
                continue
            log.warning("%s: dropped button %r: args not an object", manifest.name, label)
        else:
            log.warning("%s: dropped button %r: not a declared command or http(s) url",
                        manifest.name, label)
    return out


def build_request(entry: AppEntry, cmd: Command, args: dict) -> tuple[str, str, dict, Optional[dict]]:
    """→ (method, url, query params, json body). Args are already coerced."""
    path = cmd.path
    rest = dict(args)
    for p in cmd.path_args():
        path = path.replace("{" + p + "}", quote(str(rest.pop(p)), safe=""))
    url = entry.config.base_url + path
    if cmd.method in BODY_METHODS:
        return cmd.method, url, {}, rest
    return cmd.method, url, {k: _q(v) for k, v in rest.items()}, None


def _q(v: Any) -> str:
    return ("true" if v else "false") if isinstance(v, bool) else str(v)


def _headers(entry: AppEntry, caller: Caller) -> dict:
    h = {"X-Nexus-User": caller.user, "X-Nexus-Channel": caller.channel}
    token = entry.config.token()
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _error_reply(entry: AppEntry, resp: httpx.Response) -> Reply:
    name = entry.display_name
    message = None
    try:
        err = resp.json().get("error") or {}
        message = err.get("message") if isinstance(err, dict) else None
    except (ValueError, AttributeError):
        pass
    if resp.status_code == 401:
        return Reply(f"{name} rejected the hub's token (check {entry.config.token_env}).")
    if 400 <= resp.status_code < 500 and isinstance(message, str) and message.strip():
        return Reply(_truncate(message.strip()))
    if 400 <= resp.status_code < 500:
        return Reply(f"{name} couldn't handle that (HTTP {resp.status_code}).")
    return Reply(f"{name} is unavailable right now (HTTP {resp.status_code}).")


async def _send(
    registry: Registry, entry: AppEntry, cmd: Command, args: dict, caller: Caller,
    extra_headers: Optional[dict] = None,
) -> httpx.Response | Reply:
    method, url, params, body = build_request(entry, cmd, args)
    headers = _headers(entry, caller) | (extra_headers or {})
    try:
        async with registry.client(COMMAND_TIMEOUT) as c:
            return await c.request(method, url, params=params or None, json=body, headers=headers)
    except httpx.TimeoutException:
        log.warning("%s.%s timed out", entry.name, cmd.name)
        return Reply(f"{entry.display_name} didn't answer in time.")
    except httpx.HTTPError as exc:
        log.warning("%s.%s unreachable: %s", entry.name, cmd.name, exc)
        return Reply(f"{entry.display_name} is unreachable.")


async def call_command(
    registry: Registry, entry: AppEntry, cmd: Command, args: dict, caller: Caller,
    *, idempotency_key: Optional[str] = None,
) -> Reply:
    extra = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    resp = await _send(registry, entry, cmd, args, caller, extra)
    if isinstance(resp, Reply):
        return resp
    if resp.status_code >= 400:
        return _error_reply(entry, resp)
    try:
        body = resp.json()
        text = body["text"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty text")
    except (ValueError, KeyError, TypeError):
        log.warning("%s.%s returned a non-contract response", entry.name, cmd.name)
        return Reply(f"{entry.display_name} sent a response I couldn't read.")
    buttons = validate_buttons(entry.manifest, body.get("buttons")) if entry.manifest else []
    text, fmt = richtext.fit(text, richtext.parse_format(body.get("format")), MAX_TEXT)
    return Reply(text=text, buttons=buttons, app=entry.name, format=fmt)


async def preview_command(
    registry: Registry, entry: AppEntry, cmd: Command, args: dict, caller: Caller,
) -> Reply:
    """Contract section 6, step 1: dry-run call, then Confirm/Cancel."""
    resp = await _send(registry, entry, cmd, args, caller, {"X-Nexus-Dry-Run": "1"})
    if isinstance(resp, Reply):
        return resp
    if resp.status_code >= 400:
        return _error_reply(entry, resp)
    try:
        body = resp.json()
        preview = body["preview"]
        if not isinstance(preview, str) or not preview.strip():
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return Reply(f"{entry.display_name} sent a preview I couldn't read.")
    preview, fmt = richtext.fit(preview, richtext.parse_format(body.get("format")), MAX_TEXT)
    return Reply(text=preview, app=entry.name, confirm=(cmd.name, args), format=fmt)


async def run(
    registry: Registry, entry: AppEntry, cmd: Command, args: dict, caller: Caller,
) -> Reply:
    """Entry point for chat: a `confirm: true` command only previews."""
    if cmd.confirm:
        return await preview_command(registry, entry, cmd, args, caller)
    return await call_command(registry, entry, cmd, args, caller)


async def call_report(registry: Registry, entry: AppEntry, report_name: str) -> dict:
    """Call a declared report. Raises on any failure (the scheduler records it)."""
    if entry.manifest is None:
        raise RuntimeError(f"{entry.name}: manifest unavailable ({entry.error})")
    report = entry.manifest.reports.get(report_name)
    if report is None:
        raise RuntimeError(f"{entry.name} doesn't declare report {report_name!r}")
    headers = _headers(entry, Caller(channel="scheduler"))
    body = {} if report.method in BODY_METHODS else None
    async with registry.client(COMMAND_TIMEOUT * 3) as c:
        resp = await c.request(report.method, entry.config.base_url + report.path,
                               json=body, headers=headers)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("alert") is True:
        data["buttons"] = validate_buttons(entry.manifest, data.get("buttons"))
    return data


async def fetch_health(registry: Registry, entry: AppEntry) -> dict:
    """GET {base}/health. Never raises: {"status": "unreachable", ...} on failure."""
    try:
        async with registry.client(5.0) as c:
            resp = await c.get(f"{entry.config.base_url}/health")
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if resp.status_code != 200:
            return {"status": f"HTTP {resp.status_code}", **(data if isinstance(data, dict) else {})}
        return data if isinstance(data, dict) else {"status": "bad response"}
    except (httpx.HTTPError, ValueError) as exc:
        return {"status": "unreachable", "error": type(exc).__name__}
