"""App hub (ROADMAP H2): manifest, args, registry, adapter, router stage 2,
slash commands, /notify, buttons, app_report.

Two fake apps ("fakeapp" and "otherapp") are served by one httpx
MockTransport, so every hub → app call is real HTTP-shaped traffic with no
network. The LLM is replaced per test.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import adapter, apps, buttons, dispatch, hubctx, llm, scheduler, slash, telegram
from app import router as agent_router
from app.adapter import Button, Caller, Reply
from app.args import ArgError, coerce_args
from app.buttons import MemoryButtonStore
from app.main import app as hub_app
from app.manifest import ManifestError, parse_manifest
from app.notify import MemoryNotifyLog

TODAY = date(2026, 12, 18)  # a Friday
CALLER = Caller(user="111", channel="telegram")

FAKE_MANIFEST = {
    "schema_version": "0.1",
    "name": "fakeapp",
    "display_name": "Fake App",
    "version": "1.2.3",
    "description": "Stock monitoring and portfolio",
    "router_examples": ["how's NVDA doing", "how's my portfolio"],
    "commands": {
        "portfolio": {"description": "Portfolio overview", "method": "GET",
                      "path": "/api/portfolio/summary", "examples": ["how's my portfolio"]},
        "quote": {"description": "Price for one ticker", "method": "GET",
                  "path": "/api/quote/{ticker}",
                  "args": {"ticker": {"type": "ticker", "required": True}}},
        "suggestions": {"description": "Open suggestions", "method": "GET", "path": "/api/suggestions",
                        "args": {"status": {"type": "enum", "values": ["new", "all"]}}},
        "remind": {"description": "Reminder on a date", "method": "POST", "path": "/api/remind",
                   "args": {"when": {"type": "date", "required": True}}},
        "watch_add": {"description": "Start watching", "method": "POST", "path": "/api/watch",
                      "args": {"ticker": {"type": "ticker", "required": True}}, "confirm": True},
        "suggestion_ack": {"description": "Ack", "method": "POST",
                           "path": "/api/suggestions/{id}/ack",
                           "args": {"id": {"type": "integer", "required": True}}, "hidden": True},
    },
    "reports": {"daily_summary": {"description": "After close", "method": "POST",
                                  "path": "/api/reports/daily"}},
}

OTHER_MANIFEST = {
    "schema_version": "0.1", "name": "otherapp", "description": "Something else",
    "commands": {
        "portfolio": {"description": "Other portfolio", "method": "GET", "path": "/api/p"},
        "wipe": {"description": "Destructive", "method": "POST", "path": "/api/wipe", "hidden": True},
    },
}


class FakeApps:
    """Routes by host. `overrides[(host, path)]` = callable(request) → Response
    or an exception instance to raise."""

    def __init__(self):
        self.manifests = {"fakeapp": copy.deepcopy(FAKE_MANIFEST),
                          "otherapp": copy.deepcopy(OTHER_MANIFEST)}
        self.requests: list[httpx.Request] = []
        self.overrides: dict = {}
        self.down: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host in self.down:
            raise httpx.ConnectError("connection refused", request=request)
        hit = self.overrides.get((host, path))
        if isinstance(hit, Exception):
            raise hit
        if hit:
            return hit(request)
        if path == "/nexus/manifest":
            return httpx.Response(200, json=self.manifests[host])
        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "issues": ["market data stale"]})
        if request.headers.get("authorization") != f"Bearer tok-{host}":
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "no"}})
        if request.headers.get("x-nexus-dry-run") == "1":
            return httpx.Response(200, json={"preview": "Start watching TSLA?"})
        if path == "/api/quote/ZZZZ":
            return httpx.Response(404, json={"error": {"code": "unknown_ticker",
                                                       "message": "Couldn't find ZZZZ."}})
        if path.startswith("/api/quote/"):
            return httpx.Response(200, json={
                "text": f"{path.rsplit('/', 1)[1]} $100 (+1.0%)",
                "buttons": [
                    {"label": "Ack", "command": "suggestion_ack", "args": {"id": 7}},
                    {"label": "Other", "command": "wipe", "args": {}},  # otherapp's command
                    {"label": "Open", "url": "https://example.test/t"},
                    {"label": "Bad", "url": "javascript:alert(1)"},
                ]})
        if path == "/api/reports/daily":
            return httpx.Response(200, json={"alert": True, "text": "2 suggestions",
                                             "buttons": [{"label": "Ack", "command": "suggestion_ack",
                                                          "args": {"id": 1}}]})
        return httpx.Response(200, json={"text": f"{request.method} {path} ok"})


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("FAKE_TOKEN", "tok-fakeapp")
    monkeypatch.setenv("FAKE_NOTIFY", "notify-fake")
    monkeypatch.setenv("OTHER_TOKEN", "tok-otherapp")
    return FakeApps()


def _registry(fake, aliases=None, path=None, fallback=None) -> apps.Registry:
    configs = [
        apps.AppConfig("fakeapp", "http://fakeapp:8100", "FAKE_TOKEN", "FAKE_NOTIFY"),
        apps.AppConfig("otherapp", "http://otherapp:8200", "OTHER_TOKEN", None),
    ]
    return apps.Registry(configs, slash_aliases=aliases or {"t": "quote"},
                         slash_fallback=fallback, transport=httpx.MockTransport(fake), path=path)


@pytest.fixture
def hub(fake):
    reg = _registry(fake)
    asyncio.run(reg.refresh())
    ctx = hubctx.HubContext(buttons=MemoryButtonStore(), notify_log=MemoryNotifyLog(),
                            notifier=RecordingNotifier())
    apps.set_instance(reg)
    hubctx.set_context(ctx)
    yield reg, ctx
    apps.set_instance(None)
    hubctx.set_context(None)


class RecordingNotifier:
    def __init__(self, fail=False):
        self.sent: list[tuple[str, dict | None]] = []
        self.modes: list[str | None] = []
        self.fail = fail

    async def send(self, text, reply_markup=None, parse_mode=None):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append((text, reply_markup))
        self.modes.append(parse_mode)


def _llm(monkeypatch, route: str, command: dict | None = None):
    prompts = []

    async def fake(prompt):
        prompts.append(prompt)
        if prompt.startswith("Route this message"):
            return {"agent": route}
        return command or {"command": None}

    monkeypatch.setattr(llm, "complete_json", fake)
    return prompts


def _run(coro):
    return asyncio.run(coro)


# --- manifest ------------------------------------------------------------------


def test_manifest_parses():
    m = parse_manifest(FAKE_MANIFEST, "fakeapp")
    assert m.display_name == "Fake App"
    assert [c.name for c in m.visible_commands()] == ["portfolio", "quote", "suggestions",
                                                     "remind", "watch_add"]
    assert m.commands["quote"].usage() == "/quote <ticker>"
    assert "daily_summary" in m.reports


@pytest.mark.parametrize("mutate, msg", [
    (lambda m: m.update(schema_version="1.0"), "schema_version"),
    (lambda m: m.update(name="other"), "configured name"),
    (lambda m: m["commands"]["quote"].update(path="http://evil/x"), "plain absolute path"),
    (lambda m: m["commands"]["quote"].update(path="/api/../admin"), "plain absolute path"),
    (lambda m: m["commands"]["quote"].update(path="//evil.host/x"), "plain absolute path"),
    (lambda m: m["commands"]["quote"]["args"]["ticker"].update(required=False), "placeholder"),
    (lambda m: m["commands"]["quote"]["args"]["ticker"].update(type="symbol"), "type"),
    (lambda m: m["commands"]["suggestions"]["args"]["status"].pop("values"), "enum"),
    (lambda m: m["commands"].update({"Bad-Name": {"method": "GET", "path": "/x"}}), "name"),
])
def test_manifest_rejects(mutate, msg):
    m = copy.deepcopy(FAKE_MANIFEST)
    mutate(m)
    with pytest.raises(ManifestError, match=msg):
        parse_manifest(m, "fakeapp")


# --- args ----------------------------------------------------------------------


def _cmd(name):
    return parse_manifest(FAKE_MANIFEST, "fakeapp").commands[name]


def test_ticker_is_uppercased_and_validated():
    assert coerce_args(_cmd("quote"), {"ticker": " $nvda "}, TODAY) == {"ticker": "NVDA"}
    with pytest.raises(ArgError, match="ticker"):
        coerce_args(_cmd("quote"), {"ticker": "nvidia corp"}, TODAY)


def test_date_is_resolved_by_dates_not_llm():
    # TODAY is Fri 2026-12-18 → "next friday" is the nearest upcoming Friday.
    assert coerce_args(_cmd("remind"), {"when": "next friday"}, TODAY) == {"when": "2026-12-25"}
    assert coerce_args(_cmd("remind"), {"when": "2027-01-04"}, TODAY) == {"when": "2027-01-04"}
    with pytest.raises(ArgError, match="date"):
        coerce_args(_cmd("remind"), {"when": "whenever-ish"}, TODAY)


def test_enum_integer_required_and_strict():
    assert coerce_args(_cmd("suggestions"), {"status": "ALL"}, TODAY) == {"status": "all"}
    with pytest.raises(ArgError, match="one of"):
        coerce_args(_cmd("suggestions"), {"status": "maybe"}, TODAY)
    assert coerce_args(_cmd("suggestion_ack"), {"id": "7"}, TODAY) == {"id": 7}
    with pytest.raises(ArgError, match="whole number"):
        coerce_args(_cmd("suggestion_ack"), {"id": "7.5"}, TODAY)
    with pytest.raises(ArgError, match="needs ticker"):
        coerce_args(_cmd("quote"), {}, TODAY)
    # lenient drops invented args; strict (buttons, slash) refuses them
    assert coerce_args(_cmd("portfolio"), {"x": 1}, TODAY) == {}
    with pytest.raises(ArgError, match="doesn't take"):
        coerce_args(_cmd("portfolio"), {"x": 1}, TODAY, strict=True)


# --- registry ------------------------------------------------------------------


def test_load_apps_file_skips_bad_reserved_and_duplicates(tmp_path: Path):
    f = tmp_path / "apps.yaml"
    f.write_text("""
apps:
  - {name: good, base_url: "http://good:1/", token_env: G}
  - {name: family, base_url: "http://x:1"}
  - {name: bad, base_url: "ftp://x"}
  - {name: good, base_url: "http://dup:1"}
  - {name: off, base_url: "http://off:1", enabled: false}
slash_aliases: {T: quote}
slash_fallback: quote
""")
    out = apps.load_apps_file(f)
    assert [a.name for a in out.apps] == ["good"]
    assert out.apps[0].base_url == "http://good:1"
    assert out.slash_aliases == {"t": "quote"}
    assert out.slash_fallback == "quote"


def test_shipped_apps_file_parses():
    out = apps.load_apps_file(Path(__file__).resolve().parents[2] / "config" / "apps.yaml")
    assert [a.name for a in out.apps] == ["tradewatch"]
    assert out.apps[0].token_env == "TRADEWATCH_APP_TOKEN"
    assert out.slash_aliases["port"] == "portfolio" and out.slash_fallback == "ticker"


def test_app_down_at_startup_is_retried_and_last_good_manifest_kept(fake, monkeypatch):
    fake.down.add("fakeapp")
    reg = _registry(fake)
    _run(reg.refresh())
    assert reg.get("fakeapp").manifest is None and "ConnectError" in reg.get("fakeapp").error
    fake.down.clear()
    _run(reg.refresh_missing())  # fetched_at is fresh: not retried yet
    assert reg.get("fakeapp").manifest is None
    reg.get("fakeapp").fetched_at -= timedelta(minutes=2)
    _run(reg.refresh_missing())
    assert reg.get("fakeapp").manifest is not None
    fake.down.add("fakeapp")
    _run(reg.refresh())  # app restarting: keep routing with the last good manifest
    assert reg.get("fakeapp").manifest is not None and reg.get("fakeapp").error


# --- adapter -------------------------------------------------------------------


def test_call_builds_request_from_manifest_with_identity_headers(hub, fake):
    reg, _ = hub
    entry = reg.get("fakeapp")
    reply = _run(adapter.call_command(reg, entry, entry.manifest.commands["quote"],
                                      {"ticker": "BRK.B"}, CALLER))
    req = fake.requests[-1]
    assert str(req.url) == "http://fakeapp:8100/api/quote/BRK.B"
    assert req.headers["authorization"] == "Bearer tok-fakeapp"
    assert req.headers["x-nexus-user"] == "111" and req.headers["x-nexus-channel"] == "telegram"
    assert reply.text == "BRK.B $100 (+1.0%)" and reply.app == "fakeapp"


def test_query_and_body_args(hub, fake):
    reg, _ = hub
    e = reg.get("fakeapp")
    _run(adapter.call_command(reg, e, e.manifest.commands["suggestions"], {"status": "all"}, CALLER))
    assert fake.requests[-1].url.params["status"] == "all"
    _run(adapter.call_command(reg, e, e.manifest.commands["remind"], {"when": "2027-01-04"}, CALLER))
    assert fake.requests[-1].method == "POST"
    assert fake.requests[-1].content == b'{"when":"2027-01-04"}'


def test_response_buttons_only_same_app_declared_commands_or_http_urls(hub):
    reg, _ = hub
    e = reg.get("fakeapp")
    reply = _run(adapter.call_command(reg, e, e.manifest.commands["quote"], {"ticker": "NVDA"}, CALLER))
    assert reply.buttons == [
        Button("Ack", command="suggestion_ack", args={"id": 7}),  # hidden is fine
        Button("Open", url="https://example.test/t"),
    ]  # otherapp's "wipe" and the javascript: URL are dropped


@pytest.mark.parametrize("setup, expected", [
    (lambda f: f.down.add("fakeapp"), "Fake App is unreachable."),
    (lambda f: f.overrides.update({("fakeapp", "/api/portfolio/summary"):
                                   httpx.ReadTimeout("slow")}), "Fake App didn't answer in time."),
    (lambda f: f.overrides.update({("fakeapp", "/api/portfolio/summary"):
                                   lambda r: httpx.Response(500)}), "unavailable right now (HTTP 500)"),
    (lambda f: f.overrides.update({("fakeapp", "/api/portfolio/summary"):
                                   lambda r: httpx.Response(200, text="oops")}), "couldn't read"),
    (lambda f: f.overrides.update({("fakeapp", "/api/portfolio/summary"):
                                   lambda r: httpx.Response(404)}), "couldn't handle that (HTTP 404)"),
])
def test_app_trouble_becomes_a_reply_not_an_exception(hub, fake, setup, expected):
    reg, _ = hub
    setup(fake)
    e = reg.get("fakeapp")
    reply = _run(adapter.call_command(reg, e, e.manifest.commands["portfolio"], {}, CALLER))
    assert expected in reply.text


def test_4xx_error_message_and_401_mapping(hub, monkeypatch):
    reg, _ = hub
    e = reg.get("fakeapp")
    reply = _run(adapter.call_command(reg, e, e.manifest.commands["quote"], {"ticker": "ZZZZ"}, CALLER))
    assert reply.text == "Couldn't find ZZZZ."
    monkeypatch.setenv("FAKE_TOKEN", "wrong")
    reply = _run(adapter.call_command(reg, e, e.manifest.commands["portfolio"], {}, CALLER))
    assert "rejected the hub's token" in reply.text and "FAKE_TOKEN" in reply.text


def test_long_text_is_truncated(hub, fake):
    reg, _ = hub
    fake.overrides[("fakeapp", "/api/portfolio/summary")] = \
        lambda r: httpx.Response(200, json={"text": "x" * 5000})
    e = reg.get("fakeapp")
    reply = _run(adapter.call_command(reg, e, e.manifest.commands["portfolio"], {}, CALLER))
    assert len(reply.text) == adapter.MAX_TEXT


# --- router + dispatch ---------------------------------------------------------


def test_route_prompt_lists_apps_from_manifest(hub):
    reg, _ = hub
    p = agent_router.route_prompt("hi", [e.manifest for e in reg.ready()])
    assert "family|fakeapp|otherapp|unknown" in p
    assert "- unknown: anything none of the above covers" in p
    assert "- stock:" not in p
    assert "- fakeapp: Stock monitoring and portfolio e.g. \"how's NVDA doing\"" in p


def test_command_prompt_never_offers_hidden_commands(hub):
    reg, _ = hub
    p = agent_router.command_prompt("hi", reg.get("fakeapp").manifest)
    assert "quote(ticker: ticker)" in p and "suggestions(status: one of new|all, optional)" in p
    assert "suggestion_ack" not in p


def test_natural_language_routes_to_app_command_with_typed_args(hub, fake, monkeypatch):
    prompts = _llm(monkeypatch, "fakeapp", {"command": "quote", "args": {"ticker": "nvda"}})
    reply = _run(dispatch.process_message("how's nvidia doing", CALLER))
    assert reply.text == "NVDA $100 (+1.0%)"
    assert fake.requests[-1].url.path == "/api/quote/NVDA"
    assert len(prompts) == 2


def test_llm_choosing_a_hidden_command_is_refused(hub, fake, monkeypatch):
    _llm(monkeypatch, "fakeapp", {"command": "suggestion_ack", "args": {"id": 1}})
    n = len(fake.requests)
    reply = _run(dispatch.process_message("ack it", CALLER))
    assert reply.text.startswith("Fake App:") and "/quote <ticker>" in reply.text
    assert len(fake.requests) == n  # no app call


def test_bad_llm_args_become_a_usage_message(hub, monkeypatch):
    _llm(monkeypatch, "fakeapp", {"command": "quote", "args": {}})
    reply = _run(dispatch.process_message("price please", CALLER))
    assert "Usage: /quote <ticker>" in reply.text


def test_builtin_agents_still_route(hub, monkeypatch):
    _llm(monkeypatch, "family")

    async def family_handle(msg):
        return "family says hi"

    monkeypatch.setattr("app.dispatch.family_agent.handle", family_handle)
    assert _run(dispatch.process_message("add task x", CALLER)).text == "family says hi"


def test_confirm_command_previews_with_dry_run(hub, fake, monkeypatch):
    _llm(monkeypatch, "fakeapp", {"command": "watch_add", "args": {"ticker": "tsla"}})
    reply = _run(dispatch.process_message("watch tsla", CALLER))
    assert reply.text == "Start watching TSLA?"
    assert reply.confirm == ("watch_add", {"ticker": "TSLA"})
    assert fake.requests[-1].headers["x-nexus-dry-run"] == "1"


# --- slash fast path -----------------------------------------------------------


@pytest.fixture
def no_llm(monkeypatch):
    async def boom(prompt):
        raise AssertionError("slash commands must not call the LLM")

    monkeypatch.setattr(llm, "complete_json", boom)


@pytest.mark.parametrize("text, path", [
    ("/quote nvda", "/api/quote/NVDA"),
    ("/t amd", "/api/quote/AMD"),                    # alias from apps.yaml
    ("/quote@nexus_bot msft", "/api/quote/MSFT"),    # Telegram's /cmd@bot form
    ("/suggestions all", "/api/suggestions"),
    ("/suggestions status=new", "/api/suggestions"),
    ("/fakeapp:portfolio", "/api/portfolio/summary"),
    ("/otherapp:portfolio", "/api/p"),
])
def test_slash_runs_declared_command_without_llm(hub, fake, no_llm, text, path):
    _run(dispatch.process_message(text, CALLER))
    assert fake.requests[-1].url.path == path


def test_slash_date_arg_takes_rest_of_line(hub, fake, no_llm):
    _run(slash.handle("/remind next friday", apps.get_instance(), CALLER, TODAY))
    assert fake.requests[-1].content == b'{"when":"2026-12-25"}'


@pytest.mark.parametrize("text, expected", [
    ("/suggestion_ack 1", "Unknown command /suggestion_ack"),  # hidden
    ("/wipe", "Unknown command /wipe"),                          # hidden on otherapp
    ("/nope", "Unknown command /nope"),
    ("/portfolio", "/fakeapp:portfolio or /otherapp:portfolio"),  # ambiguous
    ("/quote", "Usage: /quote <ticker>"),
    ("/quote a b", "doesn't look like a ticker"),   # last arg takes the rest
    ("/fakeapp:portfolio x", "Too many arguments"),
    ("/otherapp:wipe", "has no /wipe"),
])
def test_slash_refusals(hub, no_llm, text, expected):
    assert expected in _run(dispatch.process_message(text, CALLER)).text


@pytest.fixture
def hub_fallback(hub, fake):
    reg = _registry(fake, fallback="t")   # fallback may name an alias
    _run(reg.refresh())
    apps.set_instance(reg)
    return reg


@pytest.mark.parametrize("text, path", [
    ("/nvda", "/api/quote/NVDA"),
    ("/brk.b", "/api/quote/BRK.B"),
    ("/quote amd", "/api/quote/AMD"),          # real commands still win
    ("/t msft", "/api/quote/MSFT"),            # and aliases
    ("/suggestions", "/api/suggestions"),
])
def test_slash_fallback_runs_bare_word(hub_fallback, fake, no_llm, text, path):
    _run(dispatch.process_message(text, CALLER))
    assert fake.requests[-1].url.path == path


@pytest.mark.parametrize("text", [
    "/nvda now",          # extra tokens: not a bare word
    "/hello_world",       # not a valid ticker
    "/nope:thing",
])
def test_slash_fallback_leaves_other_input_unknown(hub_fallback, fake, no_llm, text):
    before = len(fake.requests)
    reply = _run(dispatch.process_message(text, CALLER)).text
    assert len(fake.requests) == before
    assert "Unknown command" in reply or "No app called" in reply


def test_help_mentions_fallback(hub_fallback, no_llm):
    assert "Any other /<word> runs /t <word>." in _run(
        dispatch.process_message("/help", CALLER)).text


def test_help_lists_every_apps_visible_commands(hub, no_llm):
    text = _run(dispatch.process_message("/help", CALLER)).text
    assert "/quote <ticker>: Price for one ticker" in text
    assert "/suggestions [new|all]" in text
    assert "suggestion_ack" not in text and "wipe" not in text
    assert "/t = /quote" in text


def test_status_shows_app_health_and_issues(hub, fake, no_llm):
    fake.down.add("otherapp")
    text = _run(dispatch.process_message("/status", CALLER)).text
    assert "Fake App 1.2.3: ok" in text and "⚠️ market data stale" in text
    assert "otherapp: unreachable" in text


# --- /notify -------------------------------------------------------------------


def _notify(client, token="notify-fake", **body):
    payload = {"app": "fakeapp", "text": "BUY AMD", "priority": "high"} | body
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/notify", json=payload, headers=headers)


def test_notify_auth(hub):
    c = TestClient(hub_app)
    assert _notify(c, token=None).status_code == 401
    assert _notify(c, token="wrong").status_code == 401
    assert _notify(c, token="tok-fakeapp").status_code == 401   # app token ≠ notify token
    # otherapp has no notify_token_env → can never push
    assert _notify(c, token="", app="otherapp").status_code == 401
    assert _notify(c, app="nosuch").status_code == 401
    r = _notify(c, token="notify-fake")
    assert r.status_code == 202 and r.json() == {"status": "accepted"}


def test_notify_sends_with_buttons_and_audits(hub):
    reg, ctx = hub
    c = TestClient(hub_app)
    r = _notify(c, buttons=[
        {"label": "Acknowledge", "command": "suggestion_ack", "args": {"id": 412}},
        {"label": "Open", "url": "https://example.test/s/412"},
        {"label": "Sneaky", "command": "wipe", "args": {}},
    ])
    assert r.status_code == 202 and r.json()["dropped_buttons"] == 1
    text, markup = ctx.notifier.sent[-1]
    assert text == "Fake App: BUY AMD"
    row = markup["inline_keyboard"][0]
    assert row[0]["text"] == "Acknowledge" and row[0]["callback_data"].startswith("b:")
    assert len(row[0]["callback_data"].encode()) <= 64
    assert row[1] == {"text": "Open", "url": "https://example.test/s/412"}
    rec = ctx.notify_log.records[-1]
    assert (rec.app, rec.status, rec.priority, rec.buttons, rec.text_len) == \
        ("fakeapp", "sent", "high", 2, len("BUY AMD"))


def test_notify_dedup_within_24h(hub):
    _, ctx = hub
    c = TestClient(hub_app)
    assert _notify(c, dedup_key="sig-1").json() == {"status": "accepted"}
    assert _notify(c, dedup_key="sig-1").json() == {"status": "duplicate"}
    assert len(ctx.notifier.sent) == 1
    ctx.notify_log.records[0].created_at -= timedelta(hours=25)
    assert _notify(c, dedup_key="sig-1").json() == {"status": "accepted"}


def test_notify_rate_limit_30_per_hour(hub):
    _, ctx = hub
    c = TestClient(hub_app)
    for i in range(30):
        assert _notify(c, dedup_key=f"k{i}").status_code == 202
    r = _notify(c, dedup_key="k30")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    assert ctx.notify_log.records[-1].status == "rate_limited"
    assert len(ctx.notifier.sent) == 30


def test_notify_delivery_failure_is_502_and_not_deduped(hub):
    _, ctx = hub
    ctx.notifier.fail = True
    c = TestClient(hub_app)
    assert _notify(c, dedup_key="x").status_code == 502
    assert ctx.notify_log.records[-1].status == "failed"
    ctx.notifier.fail = False
    assert _notify(c, dedup_key="x").json() == {"status": "accepted"}  # retry goes through


def test_notify_validates_body(hub):
    c = TestClient(hub_app)
    assert _notify(c, priority="urgent").status_code == 422
    assert _notify(c, text="").status_code == 422


# --- buttons -------------------------------------------------------------------


def test_button_press_calls_same_app_hidden_command(hub, fake):
    reg, ctx = hub
    reply = Reply("BUY AMD", [Button("Ack", command="suggestion_ack", args={"id": 412})], app="fakeapp")
    markup = _run(buttons.render_keyboard(reply, ctx.buttons))
    data = markup["inline_keyboard"][0][0]["callback_data"]
    result = _run(buttons.press(data, reg, ctx.buttons, CALLER, TODAY))
    assert fake.requests[-1].url.host == "fakeapp"
    assert fake.requests[-1].url.path == "/api/suggestions/412/ack"
    assert result.text == "POST /api/suggestions/412/ack ok"


def test_forged_or_unknown_callback_reaches_nothing(hub, fake):
    reg, ctx = hub
    n = len(fake.requests)
    for data in ["b:doesnotexist", "b:", "otherapp:wipe", "b:x:y:z", "b:abc:c"]:
        r = _run(buttons.press(data, reg, ctx.buttons, CALLER, TODAY))
        assert r.text in ("This button has expired.", "That button isn't recognised.")
    assert len(fake.requests) == n


def test_button_for_command_the_app_no_longer_declares(hub, fake):
    reg, ctx = hub
    reply = Reply("x", [Button("Ack", command="suggestion_ack", args={"id": 1})], app="fakeapp")
    data = _run(buttons.render_keyboard(reply, ctx.buttons))["inline_keyboard"][0][0]["callback_data"]
    del fake.manifests["fakeapp"]["commands"]["suggestion_ack"]
    _run(reg.refresh())
    n = len(fake.requests)
    r = _run(buttons.press(data, reg, ctx.buttons, CALLER, TODAY))
    assert "no longer offers" in r.text and len(fake.requests) == n


def test_button_args_are_rechecked_strictly(hub, fake):
    reg, ctx = hub
    reply = Reply("x", [Button("Ack", command="suggestion_ack", args={"id": "abc"})], app="fakeapp")
    data = _run(buttons.render_keyboard(reply, ctx.buttons))["inline_keyboard"][0][0]["callback_data"]
    assert "whole number" in _run(buttons.press(data, reg, ctx.buttons, CALLER, TODAY)).text


def test_confirm_then_single_use_with_idempotency_key(hub, fake):
    reg, ctx = hub
    reply = Reply("Start watching TSLA?", app="fakeapp", confirm=("watch_add", {"ticker": "TSLA"}))
    row = _run(buttons.render_keyboard(reply, ctx.buttons))["inline_keyboard"][0]
    assert [b["text"] for b in row] == ["Confirm", "Cancel"]
    confirm, cancel = row[0]["callback_data"], row[1]["callback_data"]
    result = _run(buttons.press(confirm, reg, ctx.buttons, CALLER, TODAY))
    req = fake.requests[-1]
    assert result.text == "POST /api/watch ok"
    assert "x-nexus-dry-run" not in req.headers and req.headers["idempotency-key"]
    assert _run(buttons.press(confirm, reg, ctx.buttons, CALLER, TODAY)).text == "This button has expired."
    assert _run(buttons.press(cancel, reg, ctx.buttons, CALLER, TODAY)).text == "This button has expired."


def test_cancel_and_expiry(hub, fake):
    reg, _ = hub
    clock = [datetime.now(timezone.utc)]
    store = MemoryButtonStore(now=lambda: clock[0])
    reply = Reply("?", app="fakeapp", confirm=("watch_add", {"ticker": "TSLA"}))
    row = _run(buttons.render_keyboard(reply, store))["inline_keyboard"][0]
    assert _run(buttons.press(row[1]["callback_data"], reg, store, CALLER, TODAY)).text == "Cancelled."
    row = _run(buttons.render_keyboard(reply, store))["inline_keyboard"][0]
    clock[0] += timedelta(minutes=11)
    assert _run(buttons.press(row[0]["callback_data"], reg, store, CALLER, TODAY)).text == \
        "This button has expired."


def test_gateway_tap_edits_message_with_result(hub, fake):
    reg, ctx = hub
    reply = Reply("BUY AMD", [Button("Ack", command="suggestion_ack", args={"id": 5})], app="fakeapp")
    data = _run(buttons.render_keyboard(reply, ctx.buttons))["inline_keyboard"][0][0]["callback_data"]

    class Client:
        calls = []

        async def post(self, url, **kw):
            self.calls.append((url, kw))
            return httpx.Response(200, json={"ok": True})

    gw = telegram.TelegramGateway(token="T", owner_id=111)
    gw._client = Client()
    _run(gw._handle_callback({
        "id": "cb", "from": {"id": 111}, "data": data,
        "message": {"chat": {"id": 9, "type": "private"}, "message_id": 3, "text": "Fake App: BUY AMD"},
    }))
    edits = [kw["json"] for url, kw in Client.calls if url.endswith("/editMessageText")]
    assert edits == [{"chat_id": 9, "message_id": 3,
                      "text": "Fake App: BUY AMD\n\n→ POST /api/suggestions/5/ack ok"}]
    assert any(url.endswith("/answerCallbackQuery") for url, _ in Client.calls)


# --- scheduler app_report ------------------------------------------------------


def _report_job(report="daily_summary"):
    return scheduler.parse_job({
        "name": "fake-daily", "cron": "30 13 * * 1-5", "tz": "America/Los_Angeles",
        "target": {"type": "app_report", "app": "fakeapp", "report": report},
    }, {})


def test_app_report_alert_is_delivered_with_buttons(hub, fake):
    _, ctx = hub
    notifier = RecordingNotifier()
    job = _report_job()
    _run(scheduler.Scheduler([job], notifier).run_job(job))
    assert job.state.last_status == "alerted"
    text, markup = notifier.sent[0]
    assert text == "Fake App: 2 suggestions"
    assert markup["inline_keyboard"][0][0]["text"] == "Ack"
    req = fake.requests[-1]
    assert req.url.path == "/api/reports/daily" and req.headers["x-nexus-channel"] == "scheduler"


def test_app_report_undeclared_is_an_error(hub):
    job = _report_job("weekly")
    notifier = RecordingNotifier()
    _run(scheduler.Scheduler([job], notifier).run_job(job))
    assert job.state.last_status == "error" and "doesn't declare report 'weekly'" in job.state.last_error


def test_app_report_config_validation():
    with pytest.raises(scheduler.JobConfigError, match="app_report"):
        scheduler.parse_job({"name": "x", "cron": "0 0 * * *",
                             "target": {"type": "app_report", "app": "fakeapp"}}, {})


def test_shipped_tradewatch_daily_job_is_enabled():
    path = Path(__file__).resolve().parents[2] / "config" / "schedule.yaml"
    jobs = {j.name: j for j in scheduler.load_jobs(path)}
    assert jobs["tradewatch-daily"].target_desc == "app_report:tradewatch.daily_summary"
    assert jobs["tradewatch-daily"].enabled


# --- HTTP surface --------------------------------------------------------------


def test_apps_endpoint_and_reload(hub, tmp_path):
    c = TestClient(hub_app)
    body = c.get("/apps").json()["apps"]
    assert body[0]["name"] == "fakeapp" and body[0]["issues"] == ["market data stale"]
    assert "suggestion_ack" in body[0]["commands"]
    assert c.post("/apps/reload").status_code == 200


def test_handle_returns_app_reply_text(hub, no_llm):
    r = TestClient(hub_app).post("/handle", json={"message": "/quote nvda"})
    assert r.json() == {"text": "NVDA $100 (+1.0%)"}


# --- contract C1: format: html ---------------------------------------------

def _html_reply(fake, body):
    fake.overrides[("fakeapp", "/api/portfolio/summary")] = lambda r: httpx.Response(200, json=body)


def test_command_reply_format_html_is_kept(hub, fake, no_llm):
    _html_reply(fake, {"text": "<b>Portfolio</b>\n<pre>TSM  9%</pre>", "format": "html"})
    reply = _run(dispatch.process_message("/fakeapp:portfolio", CALLER))
    assert reply.format == "html" and reply.text.startswith("<b>Portfolio</b>")


@pytest.mark.parametrize("fmt", [None, "markdown", "HTML"])
def test_command_reply_without_valid_format_is_plain(hub, fake, no_llm, fmt):
    _html_reply(fake, {"text": "<b>x</b>", "format": fmt})
    reply = _run(dispatch.process_message("/fakeapp:portfolio", CALLER))
    assert reply.format == "plain" and reply.text == "<b>x</b>"


def test_handle_endpoint_strips_html_for_n8n(hub, fake, no_llm, monkeypatch):
    _html_reply(fake, {"text": "<b>Portfolio</b> &amp; more", "format": "html"})
    r = TestClient(hub_app).post("/handle", json={"message": "/fakeapp:portfolio"})
    assert r.json()["text"] == "Portfolio & more"


def test_notify_html_escapes_the_hub_label(hub):
    reg, ctx = hub
    entry = reg.get("fakeapp")
    entry.manifest = dataclasses.replace(entry.manifest, display_name="Fake & App")
    r = _notify(TestClient(hub_app), text="<b>BUY</b> AMD", format="html")
    assert r.status_code == 202
    assert ctx.notifier.sent[-1][0] == "Fake &amp; App: <b>BUY</b> AMD"
    assert ctx.notifier.modes[-1] == "HTML"


def test_notify_plain_by_default(hub):
    _, ctx = hub
    _notify(TestClient(hub_app), text="a < b")
    assert ctx.notifier.sent[-1][0] == "Fake App: a < b" and ctx.notifier.modes[-1] is None


def test_app_report_html_is_sent_as_html(hub, fake):
    fake.overrides[("fakeapp", "/api/reports/daily")] = lambda r: httpx.Response(
        200, json={"alert": True, "text": "<b>Close</b>", "format": "html"})
    notifier = RecordingNotifier()
    job = _report_job()
    _run(scheduler.Scheduler([job], notifier).run_job(job))
    assert notifier.sent[0][0] == "Fake App: <b>Close</b>" and notifier.modes[0] == "HTML"
