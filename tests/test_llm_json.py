"""Focused recovery tests for local-model JSON output."""

from llt.llm import parse_json


def test_parse_json_repairs_only_invalid_punctuation_escape():
    assert parse_json(r'{"text": "memory:\) connection"}') == {
        "text": "memory:) connection"
    }


def test_parse_json_preserves_valid_backslash_and_control_escapes():
    assert parse_json(r'{"path": "C:\\tmp", "line": "a\nb"}') == {
        "path": r"C:\tmp",
        "line": "a\nb",
    }