"""Registered standalone apps (ROADMAP H2).

`config/apps.yaml` lists the apps; each one's commands and reports come from
its own `GET /nexus/manifest`, fetched at startup, on /reload, and lazily
(at most once a minute) while an app's manifest is missing — so an app that
starts after the hub, or was down at boot, connects without a hub restart.

Tokens never live in the YAML: `token_env` names the env var holding the
bearer token the hub sends to the app; `notify_token_env` names the one the
app must present on `POST /notify`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import yaml

from .manifest import Manifest, ManifestError, parse_manifest

log = logging.getLogger(__name__)

_NAME = re.compile(r"^[a-z0-9_-]+$")
_MANIFEST_TIMEOUT = 5.0
_RETRY_MISSING_AFTER = timedelta(seconds=60)
# Built-in agents and router sentinels; an app can't shadow them.
RESERVED_NAMES = {"family", "unknown", "hub"}


class AppConfigError(ValueError):
    pass


@dataclass(frozen=True)
class AppConfig:
    name: str
    base_url: str
    token_env: Optional[str] = None
    notify_token_env: Optional[str] = None
    enabled: bool = True

    def token(self) -> str:
        return os.environ.get(self.token_env, "") if self.token_env else ""

    def notify_token(self) -> str:
        return os.environ.get(self.notify_token_env, "") if self.notify_token_env else ""


@dataclass
class AppEntry:
    config: AppConfig
    manifest: Optional[Manifest] = None
    error: Optional[str] = None
    fetched_at: Optional[datetime] = None

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def display_name(self) -> str:
        return self.manifest.display_name if self.manifest else self.config.name


def parse_app_config(raw: dict) -> AppConfig:
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise AppConfigError(f"app name {name!r} must match [a-z0-9_-]+")
    if name in RESERVED_NAMES:
        raise AppConfigError(f"app name {name!r} is reserved by the hub")
    url = raw.get("base_url", "")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise AppConfigError(f"{name}: base_url must be http(s)")
    return AppConfig(
        name=name,
        base_url=url.rstrip("/"),
        token_env=raw.get("token_env"),
        notify_token_env=raw.get("notify_token_env"),
        enabled=bool(raw.get("enabled", True)),
    )


@dataclass
class AppsFile:
    apps: list[AppConfig] = field(default_factory=list)
    slash_aliases: dict[str, str] = field(default_factory=dict)
    slash_fallback: Optional[str] = None


def load_apps_file(path: Path) -> AppsFile:
    """Missing file → no apps. Bad entries are logged and skipped."""
    if not path.exists():
        log.info("apps: %s not found, no apps registered", path)
        return AppsFile()
    doc = yaml.safe_load(path.read_text()) or {}
    out = AppsFile()
    seen: set[str] = set()
    for raw in doc.get("apps") or []:
        try:
            cfg = parse_app_config(raw or {})
        except AppConfigError as exc:
            log.error("apps: skipping entry: %s", exc)
            continue
        if cfg.name in seen:
            log.error("apps: skipping duplicate app %r", cfg.name)
            continue
        seen.add(cfg.name)
        if cfg.enabled:
            out.apps.append(cfg)
    aliases = doc.get("slash_aliases") or {}
    if isinstance(aliases, dict):
        out.slash_aliases = {str(k).lower(): str(v) for k, v in aliases.items()}
    fallback = doc.get("slash_fallback")
    if fallback:
        out.slash_fallback = str(fallback)
    return out


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Registry:
    """The hub's view of every registered app. `transport` is for tests."""

    def __init__(
        self,
        configs: list[AppConfig],
        *,
        slash_aliases: Optional[dict[str, str]] = None,
        slash_fallback: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        path: Optional[Path] = None,
    ):
        self.entries: dict[str, AppEntry] = {c.name: AppEntry(c) for c in configs}
        self.slash_aliases = slash_aliases or {}
        self.slash_fallback = slash_fallback
        self.transport = transport
        self._path = path
        self._lock = asyncio.Lock()

    @classmethod
    def from_file(cls, path: Path, **kw) -> "Registry":
        f = load_apps_file(path)
        return cls(f.apps, slash_aliases=f.slash_aliases,
                   slash_fallback=f.slash_fallback, path=path, **kw)

    def client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self.transport)

    def get(self, name: str) -> Optional[AppEntry]:
        return self.entries.get(name)

    def ready(self) -> list[AppEntry]:
        return [e for e in self.entries.values() if e.manifest]

    async def _fetch(self, entry: AppEntry) -> None:
        cfg = entry.config
        try:
            async with self.client(_MANIFEST_TIMEOUT) as c:
                resp = await c.get(f"{cfg.base_url}/nexus/manifest")
            resp.raise_for_status()
            entry.manifest = parse_manifest(resp.json(), cfg.name)
            entry.error = None
            log.info("apps: %s %s — %d commands, %d reports", cfg.name,
                     entry.manifest.version, len(entry.manifest.commands),
                     len(entry.manifest.reports))
        except (httpx.HTTPError, ValueError, ManifestError) as exc:
            # Keep the last good manifest if there was one: a restart of the
            # app shouldn't make it vanish from routing.
            entry.error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("apps: %s manifest unavailable: %s", cfg.name, entry.error)
        finally:
            entry.fetched_at = _utcnow()

    async def refresh(self) -> None:
        async with self._lock:
            await asyncio.gather(*(self._fetch(e) for e in self.entries.values()))

    async def refresh_missing(self) -> None:
        """Retry apps with no manifest, at most once per minute each."""
        now = _utcnow()
        stale = [
            e for e in self.entries.values()
            if e.manifest is None
            and (e.fetched_at is None or now - e.fetched_at >= _RETRY_MISSING_AFTER)
        ]
        if stale:
            async with self._lock:
                await asyncio.gather(*(self._fetch(e) for e in stale))

    async def reload(self) -> None:
        """Re-read apps.yaml (if loaded from a file), then refetch every manifest."""
        if self._path is not None:
            f = load_apps_file(self._path)
            old = self.entries
            self.entries = {
                c.name: (old[c.name] if c.name in old and old[c.name].config == c else AppEntry(c))
                for c in f.apps
            }
            self.slash_aliases = f.slash_aliases
            self.slash_fallback = f.slash_fallback
        await self.refresh()


_instance: Optional[Registry] = None


def set_instance(r: Optional[Registry]) -> None:
    global _instance
    _instance = r


def get_instance() -> Optional[Registry]:
    return _instance
