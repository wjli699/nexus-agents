"""App manifest (contract v0.1, docs/APP-INTEGRATION-GUIDE.md section 4).

`parse_manifest(raw, expected_name)` turns an app's `GET /nexus/manifest`
JSON into frozen dataclasses, or raises ManifestError with a reason fit for
a log line. Everything the hub later does with an app (routing, slash
commands, buttons, reports) reads these objects, never the raw JSON, so a
manifest that passes here can't make the hub call a path or a host it
shouldn't.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

SUPPORTED_MAJOR = "0"
ARG_TYPES = {"string", "integer", "number", "boolean", "ticker", "date", "enum"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
BODY_METHODS = {"POST", "PUT", "PATCH"}

_APP_NAME = re.compile(r"^[a-z0-9_-]+$")
_CMD_NAME = re.compile(r"^[a-z0-9_]+$")
_PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
# A path is appended to the configured base_url. Refuse anything that could
# point it elsewhere: scheme, authority, traversal, query/fragment.
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_\-./{}]*$")


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class ArgSpec:
    name: str
    type: str
    required: bool = False
    values: tuple[str, ...] = ()

    def usage(self) -> str:
        label = "|".join(self.values) if self.type == "enum" else self.name
        return f"<{label}>" if self.required else f"[{label}]"


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    method: str
    path: str
    args: dict[str, ArgSpec] = field(default_factory=dict)
    confirm: bool = False
    hidden: bool = False
    examples: tuple[str, ...] = ()

    def path_args(self) -> list[str]:
        return _PLACEHOLDER.findall(self.path)

    def usage(self) -> str:
        parts = [f"/{self.name}"] + [a.usage() for a in self.args.values()]
        return " ".join(parts)


@dataclass(frozen=True)
class Report:
    name: str
    description: str
    method: str
    path: str


@dataclass(frozen=True)
class Manifest:
    name: str
    display_name: str
    version: str
    description: str
    router_examples: tuple[str, ...]
    ui_url: Optional[str]
    commands: dict[str, Command]
    reports: dict[str, Report]

    def visible_commands(self) -> list[Command]:
        return [c for c in self.commands.values() if not c.hidden]


def _str(raw: dict, key: str, ctx: str, *, required: bool = True, default: str = "") -> str:
    val = raw.get(key, default)
    if val is None and not required:
        return default
    if not isinstance(val, str) or (required and not val.strip()):
        raise ManifestError(f"{ctx}: '{key}' must be a non-empty string")
    return val


def _str_list(raw: dict, key: str, ctx: str) -> tuple[str, ...]:
    val = raw.get(key) or []
    if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
        raise ManifestError(f"{ctx}: '{key}' must be a list of strings")
    return tuple(val)


def _method_path(raw: dict, ctx: str) -> tuple[str, str]:
    method = _str(raw, "method", ctx).upper()
    if method not in METHODS:
        raise ManifestError(f"{ctx}: method {method!r} not in {sorted(METHODS)}")
    path = _str(raw, "path", ctx)
    if not _SAFE_PATH.match(path) or ".." in path or "//" in path:
        raise ManifestError(f"{ctx}: path {path!r} must be a plain absolute path")
    return method, path


def _parse_arg(name: str, raw: Any, ctx: str) -> ArgSpec:
    if not _CMD_NAME.match(name):
        raise ManifestError(f"{ctx}: arg name {name!r} must match [a-z0-9_]+")
    if not isinstance(raw, dict):
        raise ManifestError(f"{ctx}.{name}: must be an object")
    typ = raw.get("type")
    if typ not in ARG_TYPES:
        raise ManifestError(f"{ctx}.{name}: type {typ!r} not in {sorted(ARG_TYPES)}")
    values: tuple[str, ...] = ()
    if typ == "enum":
        values = _str_list(raw, "values", f"{ctx}.{name}")
        if not values:
            raise ManifestError(f"{ctx}.{name}: enum needs non-empty 'values'")
    return ArgSpec(name=name, type=typ, required=bool(raw.get("required", False)), values=values)


def _parse_command(name: str, raw: Any) -> Command:
    ctx = f"commands.{name}"
    if not _CMD_NAME.match(name):
        raise ManifestError(f"{ctx}: name must match [a-z0-9_]+")
    if not isinstance(raw, dict):
        raise ManifestError(f"{ctx}: must be an object")
    method, path = _method_path(raw, ctx)
    raw_args = raw.get("args") or {}
    if not isinstance(raw_args, dict):
        raise ManifestError(f"{ctx}.args: must be an object")
    args = {n: _parse_arg(n, a, f"{ctx}.args") for n, a in raw_args.items()}
    cmd = Command(
        name=name,
        description=_str(raw, "description", ctx, required=False),
        method=method,
        path=path,
        args=args,
        confirm=bool(raw.get("confirm", False)),
        hidden=bool(raw.get("hidden", False)),
        examples=_str_list(raw, "examples", ctx),
    )
    for p in cmd.path_args():
        spec = args.get(p)
        if spec is None or not spec.required:
            raise ManifestError(f"{ctx}: path placeholder {{{p}}} needs a required arg")
    return cmd


def parse_manifest(raw: Any, expected_name: str) -> Manifest:
    if not isinstance(raw, dict):
        raise ManifestError("manifest is not a JSON object")
    version = str(raw.get("schema_version", ""))
    if version.split(".")[0] != SUPPORTED_MAJOR:
        raise ManifestError(f"unsupported schema_version {version!r} (hub speaks 0.x)")
    name = _str(raw, "name", "manifest")
    if not _APP_NAME.match(name):
        raise ManifestError(f"name {name!r} must match [a-z0-9_-]+")
    if name != expected_name:
        raise ManifestError(f"manifest name {name!r} != configured name {expected_name!r}")

    raw_cmds = raw.get("commands") or {}
    raw_reports = raw.get("reports") or {}
    if not isinstance(raw_cmds, dict) or not isinstance(raw_reports, dict):
        raise ManifestError("'commands' and 'reports' must be objects")
    reports = {}
    for rname, r in raw_reports.items():
        ctx = f"reports.{rname}"
        if not _CMD_NAME.match(rname) or not isinstance(r, dict):
            raise ManifestError(f"{ctx}: bad name or not an object")
        method, path = _method_path(r, ctx)
        if _PLACEHOLDER.search(path):
            raise ManifestError(f"{ctx}: report paths take no placeholders")
        reports[rname] = Report(rname, _str(r, "description", ctx, required=False), method, path)

    ui_url = raw.get("ui_url")
    return Manifest(
        name=name,
        display_name=_str(raw, "display_name", "manifest", required=False) or name,
        version=str(raw.get("version", "")),
        description=_str(raw, "description", "manifest"),
        router_examples=_str_list(raw, "router_examples", "manifest"),
        ui_url=ui_url if isinstance(ui_url, str) else None,
        commands={n: _parse_command(n, c) for n, c in raw_cmds.items()},
        reports=reports,
    )
