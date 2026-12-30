"""Contract C1: reply text formats (app/richtext.py)."""

import pytest

from app import richtext


@pytest.mark.parametrize("value, expected", [
    ("html", "html"), ("plain", "plain"), (None, "plain"), ("HTML", "plain"),
    ("markdown", "plain"), (1, "plain"),
])
def test_parse_format(value, expected):
    assert richtext.parse_format(value) == expected


def test_to_plain_drops_tags_and_decodes_entities():
    assert richtext.to_plain("<b>MU</b> &lt;$700 &amp; <pre>a  b</pre>") == "MU <$700 & a  b"
    assert richtext.to_plain("<b>x</b>", "plain") == "<b>x</b>"


def test_escape_only_touches_markup_characters():
    assert richtext.escape('A&B <x> "q"') == 'A&amp;B &lt;x&gt; "q"'


def test_fit_keeps_short_text_and_turns_long_html_plain():
    assert richtext.fit("<b>hi</b>", "html", 100) == ("<b>hi</b>", "html")
    text, fmt = richtext.fit("<b>" + "x" * 20 + "</b>", "html", 22)
    assert (text, fmt) == ("x" * 20, "plain")
    text, fmt = richtext.fit("<b>" + "x" * 30 + "</b>", "html", 22)
    assert fmt == "plain" and len(text) == 22 and text.endswith("…") and "<" not in text


def test_parse_mode():
    assert richtext.parse_mode("html") == "HTML" and richtext.parse_mode("plain") is None
