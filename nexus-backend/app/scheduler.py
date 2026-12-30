"""Generic in-process scheduler (ROADMAP H1).

A job = schedule + target + gate + delivery:

- **schedule**: a 5-field cron expression evaluated in the job's own
  timezone (DST-correct; croniter works on tz-aware datetimes)
- **target**: something that returns the heartbeat contract
  `{"alert": bool, "text": str | None}`:
    - `internal`: a named function in this backend (`family.heartbeat`)
    - `http`: any URL with an optional bearer token
    - `app_report`: a report declared in a registered app's manifest
      (config/apps.yaml + `GET /nexus/manifest`), resolved at run time
- **gate**: only `alert: true` produces a message (docs/HEARTBEAT.md)
- **delivery**: a Notifier (Telegram sendMessage, or the log)

Behaviour that matters at 2 AM:
- **Misfire = skip.** Runs missed while the backend was down are not
  replayed; the next run is computed from "now" after every start.
- **No overlap.** If a job is still running at its next due time, that run
  is skipped and recorded as `skipped_overlap`.
- **Failures notify once.** First failure → one message; recovery → one
  message; repeated failures in between are only logged.
- A bad job definition is logged and skipped. It never stops the other jobs or the backend.

Jobs come from a YAML file (`SCHEDULE_FILE`, default `config/schedule.yaml`).
State is in memory and exposed at `GET /scheduler/jobs`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import yaml
from croniter import croniter

from . import richtext
from .notify import Notifier

log = logging.getLogger(__name__)

Report = dict[str, Any]
TargetFn = Callable[[], Awaitable[Report]]

_DEFAULT_TIMEOUT_S = 60.0
_MAX_SLEEP_S = 30.0  # re-check at least this often (clock jumps, new jobs)


# --- internal targets ----------------------------------------------------------


def _internal_registry() -> dict[str, TargetFn]:
    # Imported lazily so this module has no import-time dependency on agents.
    from .agents import family

    return {
        "family.heartbeat": lambda: family.heartbeat(),
    }


def _http_target(url: str, method: str, token_env: Optional[str], timeout: float) -> TargetFn:
    async def call() -> Report:
        headers = {}
        if token_env:
            token = os.environ.get(token_env, "")
            if not token:
                raise RuntimeError(f"env var {token_env} is empty")
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(method, url, headers=headers, json={})
        resp.raise_for_status()
        return resp.json()

    return call


def _app_report_target(app_name: str, report: str) -> TargetFn:
    async def call() -> Report:
        # Imported lazily: apps/adapter/buttons don't need to load for a
        # schedule that only has internal jobs.
        from . import adapter, apps, hubctx
        from .adapter import Reply
        from .buttons import render_keyboard

        registry = apps.get_instance()
        entry = registry.get(app_name) if registry else None
        if entry is None:
            raise RuntimeError(f"app {app_name!r} is not registered in config/apps.yaml")
        await registry.refresh_missing()
        data = await adapter.call_report(registry, entry, report)
        if isinstance(data, dict) and data.get("alert") is True:
            text = data.get("text")
            if isinstance(text, str) and text.strip():  # else _validate_report rejects it
                fmt = richtext.parse_format(data.get("format"))
                label = entry.display_name if fmt == richtext.PLAIN else richtext.escape(
                    entry.display_name)
                data["text"] = f"{label}: {text}"
            if data.get("buttons"):
                data["reply_markup"] = await render_keyboard(
                    Reply(data["text"], data["buttons"], app=app_name), hubctx.get().buttons)
        return data

    return call


# --- job model -----------------------------------------------------------------


@dataclass
class JobState:
    next_run: Optional[datetime] = None  # UTC
    last_started: Optional[datetime] = None
    last_finished: Optional[datetime] = None
    last_status: Optional[str] = None  # ok | alerted | error | skipped_overlap
    last_error: Optional[str] = None
    consecutive_failures: int = 0
    runs: int = 0
    running: bool = False


@dataclass
class Job:
    name: str
    cron: str
    tz: ZoneInfo
    target: TargetFn
    target_desc: str
    enabled: bool = True
    timeout_s: float = _DEFAULT_TIMEOUT_S
    state: JobState = field(default_factory=JobState)

    def next_after(self, now_utc: datetime) -> datetime:
        local = now_utc.astimezone(self.tz)
        nxt = croniter(self.cron, local).get_next(datetime)
        return nxt.astimezone(timezone.utc)


class JobConfigError(ValueError):
    pass


def parse_job(raw: dict, registry: dict[str, TargetFn]) -> Job:
    """Build a Job from one YAML entry. Raises JobConfigError with a clear reason."""
    name = raw.get("name")
    if not name or not isinstance(name, str):
        raise JobConfigError("job needs a string 'name'")

    expr = raw.get("cron")
    if not isinstance(expr, str) or not croniter.is_valid(expr) or len(expr.split()) != 5:
        raise JobConfigError(f"{name}: 'cron' must be a valid 5-field expression")

    try:
        tz = ZoneInfo(raw.get("tz", "UTC"))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise JobConfigError(f"{name}: unknown tz {raw.get('tz')!r}") from exc

    target = raw.get("target") or {}
    timeout = float(raw.get("timeout_s", _DEFAULT_TIMEOUT_S))
    kind = target.get("type")
    if kind == "internal":
        fn = registry.get(target.get("name", ""))
        if fn is None:
            raise JobConfigError(
                f"{name}: unknown internal target {target.get('name')!r} "
                f"(known: {', '.join(sorted(registry))})"
            )
        desc = f"internal:{target['name']}"
    elif kind == "http":
        url = target.get("url", "")
        if not url.startswith(("http://", "https://")):
            raise JobConfigError(f"{name}: http target needs an http(s) 'url'")
        method = target.get("method", "POST").upper()
        fn = _http_target(url, method, target.get("token_env"), timeout)
        desc = f"http:{method} {url}"
    elif kind == "app_report":
        app_name, report = target.get("app"), target.get("report")
        if not isinstance(app_name, str) or not app_name or not isinstance(report, str) or not report:
            raise JobConfigError(f"{name}: app_report target needs 'app' and 'report'")
        fn = _app_report_target(app_name, report)
        desc = f"app_report:{app_name}.{report}"
    else:
        raise JobConfigError(f"{name}: target.type must be 'internal', 'http' or 'app_report'")

    return Job(
        name=name,
        cron=expr,
        tz=tz,
        target=fn,
        target_desc=desc,
        enabled=bool(raw.get("enabled", True)),
        timeout_s=timeout,
    )


def load_jobs(path: Path, registry: Optional[dict[str, TargetFn]] = None) -> list[Job]:
    """Load jobs from YAML. Missing file → no jobs. Bad entries are skipped."""
    if not path.exists():
        log.info("scheduler: %s not found, no jobs scheduled", path)
        return []
    registry = registry if registry is not None else _internal_registry()
    doc = yaml.safe_load(path.read_text()) or {}
    jobs: list[Job] = []
    seen: set[str] = set()
    for raw in doc.get("jobs") or []:
        try:
            job = parse_job(raw or {}, registry)
        except JobConfigError as exc:
            log.error("scheduler: skipping job: %s", exc)
            continue
        if job.name in seen:
            log.error("scheduler: skipping duplicate job name %r", job.name)
            continue
        seen.add(job.name)
        jobs.append(job)
    return jobs


# --- scheduler -----------------------------------------------------------------


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Scheduler:
    def __init__(
        self,
        jobs: list[Job],
        notifier: Notifier,
        now: Callable[[], datetime] = _utcnow,
    ):
        self.jobs = {j.name: j for j in jobs}
        self._notifier = notifier
        self._now = now
        self._tasks: set[asyncio.Task] = set()

    # Exposed separately from the loop so tests can drive time explicitly.
    def tick(self) -> list[str]:
        """Start every enabled job that is due. Returns the names started."""
        now = self._now()
        started = []
        for job in self.jobs.values():
            if not job.enabled:
                continue
            if job.state.next_run is None:
                job.state.next_run = job.next_after(now)
                continue
            if job.state.next_run > now:
                continue
            # Misfire policy: the next run is always computed from now, so a
            # long outage produces at most one run, not a burst of replays.
            job.state.next_run = job.next_after(now)
            if job.state.running:
                job.state.last_status = "skipped_overlap"
                log.warning("scheduler: %s still running, skipped this run", job.name)
                continue
            job.state.running = True
            task = asyncio.create_task(self.run_job(job))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            started.append(job.name)
        return started

    def seconds_until_next(self) -> float:
        now = self._now()
        pending = [
            j.state.next_run for j in self.jobs.values() if j.enabled and j.state.next_run
        ]
        if not pending:
            return _MAX_SLEEP_S
        delta = (min(pending) - now).total_seconds()
        return max(0.0, min(delta, _MAX_SLEEP_S))

    async def run(self) -> None:
        log.info("scheduler: started with %d job(s)", len(self.jobs))
        for job in self.jobs.values():
            if job.enabled:
                job.state.next_run = job.next_after(self._now())
                log.info("scheduler: %s → next %s (%s)", job.name,
                         job.state.next_run.isoformat(), job.target_desc)
        while True:
            self.tick()
            await asyncio.sleep(self.seconds_until_next() or 0.5)

    async def run_job(self, job: Job) -> None:
        """Run one job now: call target → gate → deliver. Never raises."""
        st = job.state
        st.running = True
        st.last_started = self._now()
        st.runs += 1
        try:
            report = await asyncio.wait_for(job.target(), timeout=job.timeout_s)
            alert, text = _validate_report(report)
            if alert:
                markup = report.get("reply_markup")
                mode = richtext.parse_mode(richtext.parse_format(report.get("format")))
                if mode:
                    await self._notifier.send(text, markup, parse_mode=mode)
                elif markup:
                    await self._notifier.send(text, markup)
                else:
                    await self._notifier.send(text)
                st.last_status = "alerted"
            else:
                st.last_status = "ok"
            st.last_error = None
            if st.consecutive_failures:
                await self._safe_notify(f"✅ Scheduled job '{job.name}' recovered.")
            st.consecutive_failures = 0
        except Exception as exc:  # noqa: BLE001 - a job must never kill the loop
            st.last_status = "error"
            st.last_error = f"{type(exc).__name__}: {exc}"[:500]
            st.consecutive_failures += 1
            log.error("scheduler: %s failed (%d in a row): %s",
                      job.name, st.consecutive_failures, st.last_error)
            if st.consecutive_failures == 1:
                await self._safe_notify(f"⚠️ Scheduled job '{job.name}' failed: {st.last_error}")
        finally:
            st.running = False
            st.last_finished = self._now()

    async def _safe_notify(self, text: str) -> None:
        try:
            await self._notifier.send(text)
        except Exception as exc:  # noqa: BLE001
            log.error("scheduler: could not deliver notice: %s", exc)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def status(self) -> list[dict]:
        def iso(d: Optional[datetime]) -> Optional[str]:
            return d.isoformat() if d else None

        return [
            {
                "name": j.name,
                "enabled": j.enabled,
                "cron": j.cron,
                "tz": str(j.tz),
                "target": j.target_desc,
                "next_run": iso(j.state.next_run),
                "last_started": iso(j.state.last_started),
                "last_finished": iso(j.state.last_finished),
                "last_status": j.state.last_status,
                "last_error": j.state.last_error,
                "consecutive_failures": j.state.consecutive_failures,
                "runs": j.state.runs,
                "running": j.state.running,
            }
            for j in self.jobs.values()
        ]


def _validate_report(report: Any) -> tuple[bool, str]:
    """Enforce the {alert, text} contract. Raises on a malformed report."""
    if not isinstance(report, dict) or not isinstance(report.get("alert"), bool):
        raise ValueError(f"target returned a non-report: {str(report)[:200]!r}")
    if not report["alert"]:
        return False, ""
    text = report.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("report has alert=true but no text")
    return True, text


# Module-level handle so the router can read status / trigger runs.
_instance: Optional[Scheduler] = None


def set_instance(s: Optional[Scheduler]) -> None:
    global _instance
    _instance = s


def get_instance() -> Optional[Scheduler]:
    return _instance


def next_runs(job: Job, count: int, start: datetime) -> list[datetime]:
    """Helper for tests and debugging: the next `count` run times (UTC)."""
    out, t = [], start
    for _ in range(count):
        t = job.next_after(t)
        out.append(t)
        t = t + timedelta(seconds=1)
    return out
