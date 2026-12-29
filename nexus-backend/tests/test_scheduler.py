"""Tests for the generic scheduler (ROADMAP H1).

Time is driven explicitly through a fake clock and `tick()`; nothing sleeps.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import scheduler
from app.main import app
from app.scheduler import Job, JobConfigError, Scheduler, load_jobs, next_runs, parse_job

UTC = timezone.utc


class FakeClock:
    def __init__(self, start: datetime):
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw) -> None:
        self.t += timedelta(**kw)


class RecordingNotifier:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


def _registry(result=None, exc=None):
    async def target():
        if exc:
            raise exc
        return result if result is not None else {"alert": False}

    return {"demo.heartbeat": target}


def _job(cron="0 14 * * 1-5", tz="America/Los_Angeles", result=None, exc=None, **kw) -> Job:
    raw = {"name": "j", "cron": cron, "tz": tz,
           "target": {"type": "internal", "name": "demo.heartbeat"}, **kw}
    return parse_job(raw, _registry(result, exc))


def _run(coro):
    return asyncio.run(coro)


# --- parsing --------------------------------------------------------------------


@pytest.mark.parametrize("raw, msg", [
    ({"cron": "0 14 * * *"}, "name"),
    ({"name": "x", "cron": "not cron"}, "cron"),
    ({"name": "x", "cron": "0 0 14 * * *"}, "5-field"),          # 6 fields rejected
    ({"name": "x", "cron": "0 14 * * *", "tz": "Mars/Base"}, "tz"),
    ({"name": "x", "cron": "0 14 * * *", "target": {"type": "internal", "name": "nope"}}, "unknown internal"),
    ({"name": "x", "cron": "0 14 * * *", "target": {"type": "http", "url": "ftp://x"}}, "http"),
    ({"name": "x", "cron": "0 14 * * *", "target": {"type": "shell"}}, "target.type"),
])
def test_parse_job_rejects_bad_config(raw, msg):
    with pytest.raises(JobConfigError, match=msg):
        parse_job(raw, _registry())


def test_load_jobs_skips_bad_and_duplicate_entries(tmp_path: Path):
    f = tmp_path / "schedule.yaml"
    f.write_text("""
jobs:
  - {name: good, cron: "0 14 * * 1-5", tz: America/Los_Angeles,
     target: {type: internal, name: demo.heartbeat}}
  - {name: bad, cron: "nope", target: {type: internal, name: demo.heartbeat}}
  - {name: good, cron: "0 9 * * *", target: {type: internal, name: demo.heartbeat}}
""")
    jobs = load_jobs(f, _registry())
    assert [j.name for j in jobs] == ["good"]
    assert jobs[0].cron == "0 14 * * 1-5"


def test_missing_file_means_no_jobs(tmp_path: Path):
    assert load_jobs(tmp_path / "absent.yaml", _registry()) == []


def test_shipped_schedule_file_parses_with_real_registry():
    path = Path(__file__).resolve().parents[2] / "config" / "schedule.yaml"
    jobs = load_jobs(path)
    names = {j.name for j in jobs}
    assert {"family-digest", "tradewatch-daily"} <= names
    assert "stock-movers" not in names  # stock agent retired 2026-12-27
    # family-digest stays off while n8n runs that heartbeat (would double-send).
    assert {j.name for j in jobs if j.enabled} == {"tradewatch-daily"}


# --- schedule math --------------------------------------------------------------


def test_weekday_cron_skips_weekend_and_follows_dst():
    job = _job()  # 14:00 America/Los_Angeles, Mon-Fri
    # Fri 2027-03-12 23:00 UTC (15:00 PST) → next is Mon 2027-03-15, after
    # the 2027-03-14 spring-forward: 14:00 PDT = 21:00 UTC (was 22:00 in PST).
    start = datetime(2027, 3, 12, 23, 0, tzinfo=UTC)
    first, second = next_runs(job, 2, start)
    assert first == datetime(2027, 3, 15, 21, 0, tzinfo=UTC)
    assert second == datetime(2027, 3, 16, 21, 0, tzinfo=UTC)


def test_pst_run_is_2200_utc():
    job = _job()
    start = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)  # Thu
    assert job.next_after(start) == datetime(2026, 12, 10, 22, 0, tzinfo=UTC)


# --- tick / run behaviour -------------------------------------------------------


def test_tick_starts_due_job_and_gates_quiet_report():
    async def go():
        clock = FakeClock(datetime(2026, 12, 10, 21, 59, tzinfo=UTC))
        notifier = RecordingNotifier()
        s = Scheduler([_job(result={"alert": False})], notifier, now=clock)
        assert s.tick() == []                     # first tick only plans next_run
        clock.advance(minutes=1)                  # 22:00 UTC = 14:00 PST
        assert s.tick() == ["j"]
        await asyncio.gather(*s._tasks)
        st = s.jobs["j"].state
        assert st.last_status == "ok" and notifier.sent == []
        assert st.next_run == datetime(2026, 12, 11, 22, 0, tzinfo=UTC)

    _run(go())


def test_alert_is_delivered():
    async def go():
        notifier = RecordingNotifier()
        s = Scheduler([_job(result={"alert": True, "text": "TSLA down 6.2% today"})], notifier)
        await s.run_job(s.jobs["j"])
        assert notifier.sent == ["TSLA down 6.2% today"]
        assert s.jobs["j"].state.last_status == "alerted"

    _run(go())


def test_misfire_after_outage_runs_once_not_a_burst():
    async def go():
        clock = FakeClock(datetime(2026, 12, 7, 21, 0, tzinfo=UTC))  # Mon
        s = Scheduler([_job()], RecordingNotifier(), now=clock)
        s.tick()                                  # plans Mon 22:00
        clock.advance(days=3, hours=2)            # backend "down" through Thu 23:00
        assert s.tick() == ["j"]                  # one catch-up run, not four
        await asyncio.gather(*s._tasks)
        assert s.jobs["j"].state.runs == 1
        assert s.jobs["j"].state.next_run == datetime(2026, 12, 11, 22, 0, tzinfo=UTC)

    _run(go())


def test_overlapping_run_is_skipped():
    async def go():
        clock = FakeClock(datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
        s = Scheduler([_job(cron="* * * * *", tz="UTC")], RecordingNotifier(), now=clock)
        s.tick()
        job = s.jobs["j"]
        job.state.running = True                  # pretend the last run is stuck
        clock.advance(minutes=2)
        assert s.tick() == []
        assert job.state.last_status == "skipped_overlap"

    _run(go())


def test_failure_notifies_once_then_recovery_notifies_once():
    async def go():
        notifier = RecordingNotifier()
        job = _job(exc=RuntimeError("alpha vantage down"))
        s = Scheduler([job], notifier)
        await s.run_job(job)
        await s.run_job(job)
        await s.run_job(job)
        assert job.state.consecutive_failures == 3
        assert len(notifier.sent) == 1 and "failed" in notifier.sent[0]
        assert "alpha vantage down" in job.state.last_error

        async def ok():
            return {"alert": False}

        job.target = ok
        await s.run_job(job)
        assert job.state.consecutive_failures == 0
        assert notifier.sent[-1] == "✅ Scheduled job 'j' recovered."
        assert len(notifier.sent) == 2

    _run(go())


@pytest.mark.parametrize("bad", [None, "text", {"alert": "yes"}, {"alert": True}, {"alert": True, "text": "  "}])
def test_malformed_report_is_an_error_not_a_message(bad):
    async def go():
        notifier = RecordingNotifier()

        async def target():
            return bad

        job = _job()
        job.target = target
        await Scheduler([job], notifier).run_job(job)
        assert job.state.last_status == "error"
        assert len(notifier.sent) == 1 and "failed" in notifier.sent[0]

    _run(go())


def test_timeout_is_an_error():
    async def go():
        async def slow():
            await asyncio.sleep(5)

        job = _job(timeout_s=0.05)
        job.target = slow
        await Scheduler([job], RecordingNotifier()).run_job(job)
        assert job.state.last_status == "error"
        assert "TimeoutError" in job.state.last_error

    _run(go())


def test_disabled_job_never_runs():
    clock = FakeClock(datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    s = Scheduler([_job(cron="* * * * *", tz="UTC", enabled=False)], RecordingNotifier(), now=clock)
    s.tick()
    clock.advance(minutes=5)
    assert s.tick() == []
    assert s.jobs["j"].state.next_run is None


# --- http target ----------------------------------------------------------------


def test_http_target_sends_bearer_and_parses_report(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"alert": True, "text": "2 suggestions today"})

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(scheduler.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setenv("TW_TOKEN", "s3cret")

    job = parse_job({
        "name": "tw", "cron": "15 13 * * 1-5", "tz": "America/Los_Angeles",
        "target": {"type": "http", "url": "http://host.docker.internal:8100/api/reports/daily",
                   "token_env": "TW_TOKEN"},
    }, {})
    notifier = RecordingNotifier()
    _run(Scheduler([job], notifier).run_job(job))
    assert seen == {"auth": "Bearer s3cret", "url": "http://host.docker.internal:8100/api/reports/daily"}
    assert notifier.sent == ["2 suggestions today"]


def test_http_target_missing_token_env_is_error(monkeypatch):
    monkeypatch.delenv("TW_MISSING", raising=False)
    job = parse_job({
        "name": "tw", "cron": "0 0 * * *",
        "target": {"type": "http", "url": "http://x/r", "token_env": "TW_MISSING"},
    }, {})
    _run(Scheduler([job], RecordingNotifier()).run_job(job))
    assert "TW_MISSING" in job.state.last_error


# --- HTTP surface ---------------------------------------------------------------


def test_endpoints_503_when_disabled():
    scheduler.set_instance(None)
    assert TestClient(app).get("/scheduler/jobs").status_code == 503


def test_list_and_run_endpoints():
    notifier = RecordingNotifier()
    s = Scheduler([_job(result={"alert": True, "text": "hi"})], notifier)
    scheduler.set_instance(s)
    try:
        client = TestClient(app)
        jobs = client.get("/scheduler/jobs").json()["jobs"]
        assert jobs[0]["name"] == "j" and jobs[0]["target"] == "internal:demo.heartbeat"
        body = client.post("/scheduler/jobs/j/run").json()
        assert body["last_status"] == "alerted" and body["runs"] == 1
        assert notifier.sent == ["hi"]
        assert client.post("/scheduler/jobs/nope/run").status_code == 404
    finally:
        scheduler.set_instance(None)
