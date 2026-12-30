"""Native Telegram gateway (ROADMAP M4, step 1): app/telegram.py.

Exercises authorisation, command/callback dispatch and the HTTP calls it
makes, against a fake client instead of the real Telegram API.
"""

import asyncio

import pytest

from app import dispatch, telegram
from app.adapter import Reply


class FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self._json = json_data or {}
        self.text = str(json_data)

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code != 200:
            raise Exception(f"status {self.status_code}")


class FakeClient:
    def __init__(self):
        self.calls = []  # list of (method, url, kwargs)

    async def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        return FakeResponse()

    async def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        return FakeResponse(json_data={"result": []})

    async def aclose(self):
        pass


@pytest.fixture
def gateway():
    gw = telegram.TelegramGateway(token="TOKEN", owner_id=111)
    gw._client = FakeClient()
    return gw


def _private_chat(chat_id=1):
    return {"id": chat_id, "type": "private"}


def test_authorised_owner_private_chat(gateway):
    assert gateway._authorised(111, "private") is True


def test_rejects_non_owner(gateway):
    assert gateway._authorised(222, "private") is False


def test_rejects_group_chat_even_for_owner(gateway):
    assert gateway._authorised(111, "group") is False


def test_open_when_owner_unset():
    gw = telegram.TelegramGateway(token="TOKEN", owner_id=0)
    assert gw._authorised(999, "private") is True


def test_handle_message_dispatches_and_replies(monkeypatch, gateway):
    async def fake_process(message, caller=None):
        assert message == "list"
        assert caller.user == "111" and caller.channel == "telegram"
        return Reply("your watchlist is empty")

    monkeypatch.setattr(dispatch, "process_message", fake_process)
    asyncio.run(
        gateway._handle_message(
            {"chat": _private_chat(42), "from": {"id": 111}, "text": "list"}
        )
    )
    sends = [c for c in gateway._client.calls if c[1].endswith("/sendMessage")]
    assert len(sends) == 1
    assert sends[0][2]["json"]["chat_id"] == 42
    assert sends[0][2]["json"]["text"] == "your watchlist is empty"


def test_handle_message_rejects_a_stranger(monkeypatch, gateway):
    async def boom(message, caller=None):
        raise AssertionError("process_message must not run for a rejected sender")

    monkeypatch.setattr(dispatch, "process_message", boom)
    asyncio.run(
        gateway._handle_message(
            {"chat": _private_chat(), "from": {"id": 999}, "text": "list"}
        )
    )
    assert gateway._client.calls == []


def test_handle_message_runs_registered_command(gateway):
    seen = []

    @gateway.command("start")
    async def start(chat_id, text):
        seen.append((chat_id, text))

    asyncio.run(
        gateway._handle_message(
            {"chat": _private_chat(7), "from": {"id": 111}, "text": "/start"}
        )
    )
    assert seen == [(7, "/start")]


def test_handle_callback_runs_registered_prefix_and_answers(gateway):
    seen = []

    @gateway.callback("confirm")
    async def on_confirm(chat_id, message_id, data):
        seen.append((chat_id, message_id, data))

    asyncio.run(
        gateway._handle_callback(
            {
                "id": "cbid1",
                "from": {"id": 111},
                "message": {"chat": _private_chat(5), "message_id": 9},
                "data": "confirm:3",
            }
        )
    )
    assert seen == [(5, 9, "confirm:3")]
    answers = [c for c in gateway._client.calls if c[1].endswith("/answerCallbackQuery")]
    assert len(answers) == 1
    assert answers[0][2]["json"]["callback_query_id"] == "cbid1"


def test_handle_callback_rejects_a_stranger_but_still_answers(gateway):
    seen = []

    @gateway.callback("confirm")
    async def on_confirm(chat_id, message_id, data):
        seen.append((chat_id, message_id, data))

    asyncio.run(
        gateway._handle_callback(
            {
                "id": "cbid2",
                "from": {"id": 999},
                "message": {"chat": _private_chat(), "message_id": 1},
                "data": "confirm:3",
            }
        )
    )
    assert seen == []
    answers = [c for c in gateway._client.calls if c[1].endswith("/answerCallbackQuery")]
    assert len(answers) == 1


def test_send_message_is_plain_text_by_default(gateway):
    # Agent/app text isn't HTML; "<" or "&" must not get the message rejected.
    asyncio.run(gateway.send_message(1, "AT&T < 30"))
    call = gateway._client.calls[0]
    assert call[2]["json"] == {"chat_id": 1, "text": "AT&T < 30"}


def test_send_message_parse_mode_is_opt_in(gateway):
    asyncio.run(gateway.send_message(1, "<b>hi</b>", parse_mode="HTML"))
    assert gateway._client.calls[0][2]["json"]["parse_mode"] == "HTML"


def test_delete_webhook_calls_the_right_method(gateway):
    asyncio.run(gateway._delete_webhook())
    assert gateway._client.calls[0][1] == telegram._API.format(
        token="TOKEN", method="deleteWebhook"
    )


# --- send retry: a failed connect never reached Telegram, so retry it -------

import httpx

from app import notify


class FlakyClient(FakeClient):
    """Fails to connect `failures` times, then behaves like FakeClient."""

    def __init__(self, failures, exc=httpx.ConnectError):
        super().__init__()
        self.failures = failures
        self.exc = exc
        self.attempts = 0

    async def post(self, url, **kwargs):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise self.exc("boom")
        return await super().post(url, **kwargs)


@pytest.fixture
def flaky_gateway():
    gw = telegram.TelegramGateway(token="TOKEN", owner_id=111)
    gw._retry_delays = (0, 0)
    return gw


def test_send_message_retries_a_failed_connect(flaky_gateway):
    flaky_gateway._client = FlakyClient(failures=2)
    asyncio.run(flaky_gateway.send_message(1, "hi"))
    assert flaky_gateway._client.attempts == 3
    assert len(flaky_gateway._client.calls) == 1


def test_send_message_gives_up_after_the_last_retry(flaky_gateway):
    flaky_gateway._client = FlakyClient(failures=3)
    with pytest.raises(httpx.ConnectError):
        asyncio.run(flaky_gateway.send_message(1, "hi"))
    assert flaky_gateway._client.attempts == 3


def test_send_message_does_not_retry_once_the_request_was_sent(flaky_gateway):
    # A read timeout means Telegram may already have the message: no duplicate.
    flaky_gateway._client = FlakyClient(failures=1, exc=httpx.ReadTimeout)
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(flaky_gateway.send_message(1, "hi"))
    assert flaky_gateway._client.attempts == 1


def test_answer_callback_retries_a_failed_connect(flaky_gateway):
    flaky_gateway._client = FlakyClient(failures=1)
    asyncio.run(flaky_gateway.answer_callback("cb1"))
    assert flaky_gateway._client.attempts == 2


def test_lost_reply_is_logged_and_polling_continues(monkeypatch, flaky_gateway, caplog):
    flaky_gateway._client = FlakyClient(failures=99)

    async def fake_process(text, caller=None):
        return Reply(text="answer")

    monkeypatch.setattr(dispatch, "process_message", fake_process)
    updates = [{"update_id": 7, "message": {"chat": _private_chat(), "from": {"id": 111},
                                            "text": "hello"}}]
    calls = {"n": 0}

    async def fake_get_updates():
        calls["n"] += 1
        if calls["n"] == 1:
            return updates
        raise asyncio.CancelledError

    async def no_webhook():
        return None

    monkeypatch.setattr(flaky_gateway, "_get_updates", fake_get_updates)
    monkeypatch.setattr(flaky_gateway, "_delete_webhook", no_webhook)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(flaky_gateway.run())
    assert flaky_gateway._offset == 8
    assert "telegram update 7: reply not delivered (ConnectError" in caplog.text


def test_notifier_retries_a_failed_connect():
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json={"ok": True})

    n = notify.TelegramNotifier("TOKEN", 111, transport=httpx.MockTransport(handler),
                                retry_delays=(0,))
    asyncio.run(n.send("hello"))
    assert attempts["n"] == 2


def test_notifier_raises_when_telegram_stays_unreachable():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    n = notify.TelegramNotifier("TOKEN", 111, transport=httpx.MockTransport(handler),
                                retry_delays=(0,))
    with pytest.raises(httpx.ConnectError):
        asyncio.run(n.send("hello"))


# --- contract C1: format: html ---------------------------------------------

class RejectHtmlClient(FakeClient):
    """Telegram answering 400 "can't parse entities" to any parse_mode."""

    async def post(self, url, **kwargs):
        kwargs = {**kwargs, "json": dict(kwargs["json"])}  # snapshot: the caller mutates it
        self.calls.append(("post", url, kwargs))
        if kwargs["json"].get("parse_mode"):
            return FakeResponse(400, {"description": "can't parse entities"})
        return FakeResponse()


def test_html_reply_is_sent_with_parse_mode(gateway):
    asyncio.run(gateway.send_reply(1, Reply("<b>MU</b>", format="html")))
    assert gateway._client.calls[0][2]["json"]["parse_mode"] == "HTML"


def test_plain_reply_has_no_parse_mode(gateway):
    asyncio.run(gateway.send_reply(1, Reply("<b>MU</b>")))
    assert "parse_mode" not in gateway._client.calls[0][2]["json"]


def test_rejected_html_is_resent_as_plain(gateway):
    gateway._client = RejectHtmlClient()
    asyncio.run(gateway.send_reply(1, Reply("<b>MU</b> &amp; <i>more", format="html")))
    first, second = (c[2]["json"] for c in gateway._client.calls)
    assert first["parse_mode"] == "HTML"
    assert "parse_mode" not in second and second["text"] == "MU & more"


def test_overlong_html_goes_plain_instead_of_cutting_a_tag(gateway):
    asyncio.run(gateway.send_message(1, "<b>" + "x" * 5000 + "</b>", parse_mode="HTML"))
    sent = gateway._client.calls[0][2]["json"]
    assert "parse_mode" not in sent and "<" not in sent["text"]


def test_button_result_in_html_escapes_the_original(monkeypatch, gateway):
    async def fake_press(*a, **kw):
        return Reply("<b>Done</b>", format="html")

    async def no_keyboard(reply, store):
        return None

    monkeypatch.setattr(telegram.buttons, "press", fake_press)
    monkeypatch.setattr(telegram.buttons, "render_keyboard", no_keyboard)
    monkeypatch.setattr(telegram.hubctx, "get", lambda: type("C", (), {"buttons": None})())
    asyncio.run(gateway._on_button(1, {"message_id": 9, "text": "AT&T <30"}, "b:x", 111))
    sent = gateway._client.calls[0][2]["json"]
    assert sent["text"] == "AT&amp;T &lt;30\n\n→ <b>Done</b>" and sent["parse_mode"] == "HTML"


def test_notifier_resends_rejected_html_as_plain():
    bodies = []

    def handler(request):
        import json
        body = json.loads(request.content)
        bodies.append(body)
        if body.get("parse_mode"):
            return httpx.Response(400, json={"description": "can't parse entities"})
        return httpx.Response(200, json={"ok": True})

    n = notify.TelegramNotifier("TOKEN", 111, transport=httpx.MockTransport(handler),
                                retry_delays=(0,))
    asyncio.run(n.send("<b>Close</b> &amp;", parse_mode="HTML"))
    assert bodies[1] == {"chat_id": 111, "text": "Close &"}
