"""Tests for the transport-free evidence-link prototype."""
import json

import pytest

from app.services.evidence_links import (
    classification_messages, eligible, next_stage, parse_reference_codes,
)


@pytest.mark.parametrize("disabled", [
    "team_enabled", "user_enabled", "provider_configured", "release_enabled",
])
def test_each_gate_independently_blocks(disabled):
    policy = dict(team_enabled=True, user_enabled=True,
                  provider_configured=True, release_enabled=True)
    assert eligible(**policy)
    policy[disabled] = False
    assert not eligible(**policy)


def test_release_defaults_off():
    assert not eligible(team_enabled=True, user_enabled=True,
                        provider_configured=True)


@pytest.mark.parametrize("seconds,complete,content,claimed,expected", [
    (59, False, True, set(), None),
    (60, False, True, set(), "minute_1"),
    (60, False, False, set(), None),
    (70, False, True, {"minute_1"}, None),
    (300, False, True, {"minute_1"}, "minute_5"),
    (400, False, True, set(), "minute_5"),
    (400, False, True, {"minute_5"}, None),
    (20, True, True, set(), "complete"),
    (400, True, True, {"minute_1", "minute_5"}, "complete"),
    (400, True, True, {"complete"}, None),
    (400, True, False, set(), None),
])
def test_checkpoints(seconds, complete, content, claimed, expected):
    assert next_stage(elapsed_seconds=seconds, consultation_complete=complete,
                      has_content=content, claimed=claimed) == expected


def test_links_are_constructed_from_catalogue():
    refs = parse_reference_codes('{"codes":["NG136","NG28"]}')
    assert [ref.url for ref in refs] == [
        "https://www.nice.org.uk/guidance/ng136",
        "https://www.nice.org.uk/guidance/ng28",
    ]
    assert parse_reference_codes('{"codes":[]}') == ()


@pytest.mark.parametrize("raw", [
    '{"codes":["NG999999"]}',
    '{"codes":["https://evil.example"]}',
    '{"codes":["NG136","NG136"]}',
    '{"codes":[],"advice":"take a drug"}',
    '{"codes":[],"codes":["NG136"]}',
    '{"codes":[null]}',
    '[]',
    'not json',
    '{"codes":[["NG136"]]}',
])
def test_invalid_model_response_fails_closed(raw):
    with pytest.raises(ValueError):
        parse_reference_codes(raw)


def test_working_notes_without_transcript():
    system, source = classification_messages(
        redacted_transcript="", redacted_working_notes="Hypertension discussed")
    assert "Never infer a diagnosis" in system
    assert json.loads(source)["redacted_working_notes"] == "Hypertension discussed"


def test_empty_content_rejected():
    with pytest.raises(ValueError):
        classification_messages(redacted_transcript=" ", redacted_working_notes="")
