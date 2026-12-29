"""llm.py — JSON extraction shared by every classifier."""

from app.llm import _extract_json


def test_extract_prefers_response_over_thinking():
    assert _extract_json({"response": '{"a": 1}', "thinking": '{"a": 2}'}) == {"a": 1}


def test_extract_falls_back_to_thinking_field():
    # JOURNAL.md #10
    assert _extract_json({"response": "  ", "thinking": '{"a": 2}'}) == {"a": 2}


def test_extract_from_surrounding_prose():
    assert _extract_json({"response": 'sure: {"x": "y"} done'}) == {"x": "y"}


def test_extract_none_on_garbage_or_non_object():
    assert _extract_json({"response": "not json"}) is None
    assert _extract_json({"response": "[1, 2, 3]"}) is None
    assert _extract_json({"response": ""}) is None
