"""Reply text formats (contract change C1, 2026-12-29).

An app may mark any text it sends (command reply, report, `/notify`) with
`"format": "html"`. The hub then sends it to Telegram with
`parse_mode=HTML`, so the app can use Telegram's HTML subset (`<b>`, `<i>`,
`<code>`, `<pre>`, `<a href>`), e.g. a `<pre>` block for aligned columns.
Anything else, or no `format`, is plain text, sent as is.

Safety rules the hub keeps:
- Hub-written text placed next to app HTML (the "App:" label, a button's
  original message) is escaped.
- HTML that is too long is converted to plain text before truncating, so a
  cut never leaves a dangling tag.
- If Telegram rejects the HTML, the gateway and notifier resend the same
  message as plain text (`to_plain`) rather than drop it.
- Channels without rich text (the n8n `/handle` path) get `to_plain`.
"""

from __future__ import annotations

import html
import re
from typing import Any

PLAIN = "plain"
HTML = "html"
FORMATS = {PLAIN, HTML}

_TAG = re.compile(r"<[^>]*>")


def parse_format(value: Any) -> str:
    """Contract value → `plain` or `html`. Unknown values are plain."""
    return value if isinstance(value, str) and value in FORMATS else PLAIN


def escape(text: str) -> str:
    """Plain text that is about to be joined with HTML."""
    return html.escape(text, quote=False)


def to_plain(text: str, fmt: str = HTML) -> str:
    """HTML → readable plain text (tags dropped, entities decoded)."""
    if fmt != HTML:
        return text
    return html.unescape(_TAG.sub("", text))


def parse_mode(fmt: str) -> str | None:
    """Telegram `parse_mode` for a format."""
    return "HTML" if fmt == HTML else None


def fit(text: str, fmt: str, limit: int) -> tuple[str, str]:
    """Keep text within `limit`; overlong HTML becomes plain before the cut."""
    if len(text) <= limit:
        return text, fmt
    if fmt == HTML:
        text, fmt = to_plain(text), PLAIN
        if len(text) <= limit:
            return text, fmt
    return text[: limit - 1] + "…", fmt
