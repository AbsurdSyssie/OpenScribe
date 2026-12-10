from __future__ import annotations

import json
import hashlib
import re
from types import SimpleNamespace

import pytest

from app.services.redaction import Span
from app.services import redaction
from app.services import redaction_policy
from scripts.redaction_benchmark import (
    _apply_allowlist_raw,
    _apply_family_terms_raw,
    _merge_overlaps,
    load_corpus,
    score_cases,
    run,
    validate_overlay,
    MEDICATION_ASSET_PATH,
)


def _case():
    text = "Avery called from 555-0101 and said keep my job private."
    pii = text.index("Avery")
    phone = text.index("555-0101")
    preserve = text.index("my job")
    return {"id": "synthetic-1", "transcript": text, "annotations": [
        {"start": pii, "end": pii + 5, "text": "Avery", "kind": "redact", "category": "person"},
        {"start": phone, "end": phone + 8, "text": "555-0101", "kind": "redact", "category": "phone"},
        {"start": preserve, "end": preserve + 6, "text": "my job", "kind": "preserve", "category": "context"},
    ]}


def test_score_full_partial_uncovered_and_preserve_false_positive():
    case = _case()
    p, phone, keep = case["annotations"]
    spans = [Span(p["start"], p["end"], "PERSON", .9),
             Span(phone["start"] + 2, phone["end"] - 1, "PHONE", .9),
             Span(keep["start"] - 3, keep["end"] + 4, "MISC", .4)]
    result = score_cases([case], lambda _text: spans)
    assert result["totals"] == {"full": 1, "partial": 1, "preserve_checked": 1, "false_positive": 1}
    assert result["by_category"]["person"]["full"] == 1
    assert result["by_category"]["phone"]["partial"] == 1
    assert {failure["kind"] for failure in result["failures"]} == {
        "required_pii", "preserve_false_positive"
    }
    assert "Avery" not in json.dumps(result)
    assert "555-0101" not in json.dumps(result)


def test_score_uncovered_and_optional_offset_only_diagnostics():
    case = _case()
    result = score_cases([case], lambda _text: [], diagnostics=True)
    assert result["totals"]["uncovered"] == 2
    assert result["cases"][0]["detections"] == []
    assert result["failures"][0]["offsets"] == {"start": 0, "end": 5}
    assert "Avery" not in json.dumps(result)


def test_adjacent_ranges_together_fully_cover_required_annotation():
    case = _case()
    annotation = case["annotations"][0]
    start, end = annotation["start"], annotation["end"]
    result = score_cases([case], lambda _text: [
        Span(start, start + 2, "PERSON", .8), Span(start + 2, end, "PERSON", .8),
    ])
    assert result["totals"]["full"] == 1
    assert "partial" not in result["totals"]


def test_optional_house_number_and_punctuation_tolerant_postal_label():
    case = {"id": "address", "transcript": "27 St Anne's Rd, Exampleton", "annotations": [
        {"start": 3, "end": 27, "text": "St Anne's Rd, Exampleton", "kind": "redact",
         "category": "postal_address", "ignore_separators": True},
    ]}
    # The property number is outside the required label; a missed comma/space does not count as
    # an identifying-character miss.
    ann = case["annotations"][0]
    result = score_cases([case], lambda _text: [Span(ann["start"], ann["end"], "LOCATION", .9)])
    assert result["totals"]["full"] == 1
    result = score_cases([case], lambda _text: [
        Span(ann["start"], ann["start"] + 2, "LOCATION", .9),
        Span(ann["start"] + 3, ann["end"], "LOCATION", .9),
    ])
    assert result["totals"]["full"] == 1


def test_separator_tolerance_still_detects_partial_postcode_coverage():
    text = "St Thomas Street, London SE1 9RY"
    start = text.index("St Thomas")
    case = {"id": "address-partial", "transcript": text, "annotations": [
        {"start": start, "end": len(text), "text": text[start:], "kind": "redact",
         "category": "postal_address", "ignore_separators": True},
    ]}
    result = score_cases([case], lambda _text: [Span(start, len(text) - 1, "LOCATION", .9)])
    assert result["totals"]["partial"] == 1


def test_separator_only_detection_is_uncovered():
    text = "Oak Road, Bristol BS1 4QA"
    start = 0
    case = {"id": "address-separator-only", "transcript": text, "annotations": [
        {"start": start, "end": len(text), "text": text, "kind": "redact",
         "category": "postal_address", "ignore_separators": True},
    ]}
    separator = text.index(",")
    result = score_cases([case], lambda _text: [Span(separator, separator + 1, "LOCATION", .9)])
    assert result["totals"]["uncovered"] == 1


def test_old_labels_remain_strict_and_ignore_separators_is_address_only(tmp_path):
    case = _case()
    annotation = case["annotations"][0]
    start, end = annotation["start"], annotation["end"]
    strict = score_cases([case], lambda _text: [Span(start + 1, end, "PERSON", .9)])
    assert strict["totals"]["partial"] == 1
    annotation["ignore_separators"] = True
    annotation["category"] = "person"
    # Explicit opt-in is constrained to address labels during corpus validation.
    path = tmp_path / "bad.json"
    path.write_text(json.dumps([case]), encoding="utf-8")
    with pytest.raises(ValueError, match="only valid"):
        load_corpus(path)


def test_v9_optional_numbers_are_trimmed_only_from_address_labels():
    from pathlib import Path
    from scripts import redaction_benchmark

    corpus_path = Path(redaction_benchmark.__file__).resolve().parents[1] / "plans" / "redaction-work" / "corpus-v9.json"
    cases, _ = load_corpus(corpus_path)
    addresses = [ann for case in cases for ann in case["annotations"] if ann["category"] == "postal_address"]
    assert len(addresses) == 10
    assert all(ann["ignore_separators"] for ann in addresses)
    assert all(not re.match(r"\d+[A-Za-z]?(?:,\s*\d+[A-Za-z]?)?\s", ann["text"]) for ann in addresses)


def test_allowlist_requires_spacy_recognizer_and_exact_normalized_span():
    spacy = SimpleNamespace(start=0, end=5, entity_type="PERSON",
                            recognition_metadata={"recognizer_name": "SpacyRecognizer"})
    structured = SimpleNamespace(start=0, end=5, entity_type="PERSON",
                                 recognition_metadata={"recognizer_name": "PatternRecognizer"})
    partial = SimpleNamespace(start=0, end=4, entity_type="PERSON",
                              recognition_metadata={"recognizer_name": "SpacyRecognizer"})
    kept = _apply_allowlist_raw("Avery", [spacy, structured, partial], ["avery"])
    assert kept == [structured, partial]
    internal = SimpleNamespace(start=0, end=3, entity_type="PERSON",
                               recognition_metadata={"recognizer_name": "SpacyRecognizer"})
    assert _apply_allowlist_raw("Dada", [internal], ["dad"]) == [internal]


@pytest.mark.parametrize("text,term,expected_exempt", [
    ("my dad called today", "dad", True),
    ("your Dad is here", "Dad", True),
    ("his dad surname is unknown", "dad", False),
    ("my first name is Dad", "Dad", False),
    ("I go by Dad", "Dad", False),
    ("Dad Smith called", "Dad", False),
    ("my Dad Smith called", "Dad", False),
    ("the Dad family called", "Dad", False),
    ("my dad is called Dad", "dad", True),
    ("my dad is called Dad", "Dad", False),
    ("dad called today", "dad", False),
])
def test_family_term_exemption_is_exact_and_contextual(text, term, expected_exempt):
    start = text.index(term)
    result = SimpleNamespace(start=start, end=start + len(term), entity_type="PERSON",
                             recognition_metadata={"recognizer_name": "SpacyRecognizer"})
    kept = _apply_family_terms_raw(text, [result], ["dad"])
    assert (kept == []) is expected_exempt


def test_family_term_does_not_exempt_non_spacy_or_word_internal_spans():
    text = "my dad and my Dada"
    relation = SimpleNamespace(start=3, end=6, entity_type="PERSON",
                               recognition_metadata={"recognizer_name": "PatternRecognizer"})
    internal = SimpleNamespace(start=14, end=17, entity_type="PERSON",
                               recognition_metadata={"recognizer_name": "SpacyRecognizer"})
    assert _apply_family_terms_raw(text, [relation, internal], ["dad"]) == [relation, internal]


def test_union_merges_overlaps_but_keeps_adjacent_ranges_separate():
    merged = _merge_overlaps([Span(0, 4, "A", .4), Span(3, 7, "B", .8), Span(7, 9, "C", .9)])
    assert [(span.start, span.end) for span in merged] == [(0, 7), (7, 9)]
    assert merged[0].entity_type == "A+B"


def test_corpus_rejects_bad_offsets_overlap_and_duplicate_ids(tmp_path):
    case = _case()
    case["annotations"][0]["start"] = 1
    path = tmp_path / "bad.json"
    path.write_text(json.dumps([case]), encoding="utf-8")
    with pytest.raises(ValueError, match="text does not match"):
        load_corpus(path)

    case = _case()
    case["annotations"].append({"start": 2, "end": 4, "text": "er", "kind": "preserve", "category": "x"})
    path.write_text(json.dumps([case]), encoding="utf-8")
    with pytest.raises(ValueError, match="overlap"):
        load_corpus(path)

    case = _case()
    path.write_text(json.dumps([case, case]), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate id"):
        load_corpus(path)


def test_overlay_requires_version_and_valid_values():
    assert validate_overlay(b'{"schema_version":1,"threshold":0.4,"overlap_policy":"union"}') == {
        "schema_version": 1, "threshold": 0.4, "overlap_policy": "union", "allowlist": []
    }
    with pytest.raises(ValueError, match="schema_version"):
        validate_overlay(b'{"threshold":0.4}')
    with pytest.raises(ValueError, match="threshold"):
        validate_overlay(b'{"schema_version":1,"threshold":2}')
    with pytest.raises(ValueError, match="overlap_policy"):
        validate_overlay(b'{"schema_version":1,"overlap_policy":"unsafe"}')
    assert "family_terms" not in validate_overlay(b'{"schema_version":1}')
    assert validate_overlay(b'{"schema_version":1,"family_terms":["Dad"]}') ["family_terms"] == ["Dad"]
    with pytest.raises(ValueError, match="family_terms"):
        validate_overlay(b'{"schema_version":1,"family_terms":[""]}')


def test_legacy_medication_mode_is_scoped_and_reported_with_lexicon_hash(monkeypatch, tmp_path):
    corpus_path = tmp_path / "corpus.json"
    corpus_path.write_text(json.dumps([_case()]), encoding="utf-8")
    output_path = tmp_path / "report.json"
    original_loader = redaction_policy._native_medication_terms
    observed = []

    def fake_detect(*_args, **_kwargs):
        observed.append(redaction_policy._native_medication_terms())
        return SimpleNamespace(spans=[])

    monkeypatch.setattr("app.services.redaction._detect_with_presidio", fake_detect)
    run(corpus_path, output_path, None, False)
    shipped_report = json.loads(output_path.read_text(encoding="utf-8"))
    assert shipped_report["provenance"]["medication_lexicon_mode"] == "shipped"
    assert observed[0] == original_loader()
    run(corpus_path, output_path, None, False, legacy_medication_terms=True)
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert observed[1] == frozenset()
    assert redaction_policy._native_medication_terms is original_loader
    assert report["provenance"]["medication_lexicon_mode"] == "legacy_four"
    assert report["provenance"]["medication_lexicon_sha256"] == hashlib.sha256(
        MEDICATION_ASSET_PATH.read_bytes()
    ).hexdigest()


@pytest.mark.parametrize("trial,street_enabled,overlap_enabled", [
    ("baseline", False, False),
    ("overlap-only", False, True),
    ("street-only", True, False),
    ("combined", True, True),
])
def test_address_trial_hooks_are_scoped_and_reported(
    monkeypatch, tmp_path, trial, street_enabled, overlap_enabled
):
    corpus_path = tmp_path / "corpus.json"
    corpus_path.write_text(json.dumps([_case()]), encoding="utf-8")
    output_path = tmp_path / "report.json"
    street_calls = []
    overlap_calls = []
    def street(text, spans):
        street_calls.append(text)
        return []

    def overlap(spans):
        overlap_calls.append(spans)
        return spans

    monkeypatch.setattr(redaction, "native_private_street_spans", street)
    monkeypatch.setattr(redaction, "_resolve_native_address_overlaps", overlap)
    def fake_detect(*_args, **_kwargs):
        redaction.native_private_street_spans("synthetic", [])
        redaction._resolve_native_address_overlaps([])
        return SimpleNamespace(spans=[])

    monkeypatch.setattr(redaction, "_detect_with_presidio", fake_detect)
    run(corpus_path, output_path, None, False, address_trial=trial)
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["provenance"]["address_trial"] == trial
    assert report["provenance"]["address_trial_hooks"] == {
        "native_private_street_spans": street_enabled,
        "_resolve_native_address_overlaps": overlap_enabled,
    }
    assert report["provenance"]["tldextract"] == {
        "mode": "offline bundled suffix list", "suffix_list_urls": [], "cache_dir": None,
    }
    assert bool(street_calls) is street_enabled
    assert bool(overlap_calls) is overlap_enabled
    # run() restores the exact state it entered with; pytest's monkeypatch fixture then
    # restores the production hooks after this test exits.
    assert redaction.native_private_street_spans is street
    assert redaction._resolve_native_address_overlaps is overlap
