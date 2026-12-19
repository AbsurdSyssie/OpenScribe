#!/usr/bin/env python3
"""Score native redaction spans against a small, labelled synthetic corpus.

This is an offline benchmark only. It does not create database sessions or call
providers, and report files never contain transcript or annotation text.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app.services import redaction, redaction_policy


SCHEMA_VERSION = 1
DEFAULT_THRESHOLD = 0.35
SPACY_ENTITY_TYPES = {"PERSON", "LOCATION", "GPE", "DATE_TIME", "NRP", "ORGANIZATION"}
MEDICATION_ASSET_PATH = Path(redaction_policy.__file__).resolve().parents[1] / "redaction" / "medications.json"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_corpus(path: Path) -> tuple[list[dict[str, Any]], bytes]:
    raw = path.read_bytes()
    try:
        cases = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("corpus must be valid UTF-8 JSON") from exc
    if not isinstance(cases, list):
        raise ValueError("corpus must be a top-level list")
    ids: set[str] = set()
    for case_index, case in enumerate(cases):
        label = f"case[{case_index}]"
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
            raise ValueError(f"{label}: id must be a non-empty string")
        if case["id"] in ids:
            raise ValueError(f"{label}: duplicate id")
        ids.add(case["id"])
        transcript = case.get("transcript")
        annotations = case.get("annotations")
        if not isinstance(transcript, str) or not isinstance(annotations, list):
            raise ValueError(f"{label}: transcript and annotations are required")
        ranges: list[tuple[int, int]] = []
        for ann_index, ann in enumerate(annotations):
            ann_label = f"{label}.annotations[{ann_index}]"
            if not isinstance(ann, dict):
                raise ValueError(f"{ann_label}: annotation must be an object")
            start, end = ann.get("start"), ann.get("end")
            if type(start) is not int or type(end) is not int or start < 0 or end <= start or end > len(transcript):
                raise ValueError(f"{ann_label}: invalid offsets")
            if ann.get("text") != transcript[start:end]:
                raise ValueError(f"{ann_label}: text does not match transcript offsets")
            if not isinstance(ann.get("kind"), str) or ann["kind"] not in {"redact", "preserve"}:
                raise ValueError(f"{ann_label}: kind must be redact or preserve")
            if not isinstance(ann.get("category"), str) or not ann["category"].strip():
                raise ValueError(f"{ann_label}: category must be a non-empty string")
            if "ignore_separators" in ann:
                if type(ann["ignore_separators"]) is not bool:
                    raise ValueError(f"{ann_label}: ignore_separators must be a boolean")
                if ann["ignore_separators"] and (ann["kind"] != "redact" or ann["category"] != "postal_address"):
                    raise ValueError(f"{ann_label}: ignore_separators is only valid for redact postal_address labels")
                if ann["ignore_separators"] and not any(char.isalnum() for char in transcript[start:end]):
                    raise ValueError(f"{ann_label}: postal_address label must contain identifying characters")
            ranges.append((start, end))
        ordered = sorted(ranges)
        if any(ordered[i][0] < ordered[i - 1][1] for i in range(1, len(ordered))):
            raise ValueError(f"{label}: annotations overlap")
    return cases, raw


def validate_overlay(raw: bytes) -> dict[str, Any]:
    try:
        config = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("overlay must be valid UTF-8 JSON") from exc
    if (not isinstance(config, dict) or type(config.get("schema_version")) is not int
            or config.get("schema_version") != SCHEMA_VERSION):
        raise ValueError("overlay schema_version must be 1")
    threshold = config.get("threshold", DEFAULT_THRESHOLD)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        raise ValueError("threshold must be between 0 and 1")
    policy = config.get("overlap_policy", "existing")
    if not isinstance(policy, str) or policy not in {"existing", "union"}:
        raise ValueError("overlap_policy must be existing or union")
    allowlist = config.get("allowlist", [])
    if not isinstance(allowlist, list) or any(not isinstance(value, str) or not value for value in allowlist):
        raise ValueError("allowlist must be a list of non-empty strings")
    result = {"schema_version": SCHEMA_VERSION, "threshold": float(threshold),
              "overlap_policy": policy, "allowlist": allowlist}
    if "family_terms" in config:
        family_terms = config["family_terms"]
        if not isinstance(family_terms, list) or any(not isinstance(value, str) or not value for value in family_terms):
            raise ValueError("family_terms must be a list of non-empty strings")
        result["family_terms"] = family_terms
    return result


def _merge_overlaps(spans: list[redaction.Span]) -> list[redaction.Span]:
    """Union overlapping ranges while retaining all entity labels for diagnosis."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda span: (span.start, span.end))
    merged: list[redaction.Span] = []
    start, end = ordered[0].start, ordered[0].end
    labels = {ordered[0].entity_type}
    score = ordered[0].score
    for span in ordered[1:]:
        if span.start < end:
            end = max(end, span.end)
            labels.add(span.entity_type)
            score = max(score, span.score)
        else:
            merged.append(redaction.Span(start, end, "+".join(sorted(labels)), score))
            start, end, labels, score = span.start, span.end, {span.entity_type}, span.score
    merged.append(redaction.Span(start, end, "+".join(sorted(labels)), score))
    return merged


def _apply_allowlist_raw(text: str, results: list[Any], values: list[str]) -> list[Any]:
    """Exempt exact whole spans only when Presidio identifies SpacyRecognizer."""
    allow = {value.casefold() for value in values}
    kept = []
    for result in results:
        metadata = getattr(result, "recognition_metadata", None) or {}
        recognizer_name = metadata.get("recognizer_name") if isinstance(metadata, dict) else None
        if _is_exact_spacy_term(text, result, recognizer_name, allow)[0]:
            continue
        kept.append(result)
    return kept


def _is_exact_spacy_term(text: str, result: Any, recognizer_name: Any, terms: set[str]) -> tuple[bool, int, int]:
    """Shared gate for exact whole-word exemptions; callers decide which terms qualify."""
    entity_type = str(getattr(result, "entity_type", ""))
    bounds = redaction.normalize_span_bounds(text, result.start, result.end, entity_type)
    if (bounds is None or recognizer_name != "SpacyRecognizer" or entity_type not in SPACY_ENTITY_TYPES):
        return False, 0, 0
    start, end = bounds
    left_boundary = start == 0 or not (text[start - 1].isalnum() or text[start - 1] == "_")
    right_boundary = end == len(text) or not (text[end].isalnum() or text[end] == "_")
    exact = left_boundary and right_boundary and text[start:end].casefold() in terms
    return exact, start, end


_IDENTITY_PREFIX = re.compile(
    r"(?:\b(?:first|family|last|sur)\s+name\s+(?:is\s+)?|\bname\s+is\s+|\bcalled\s+|\bgo\s+by\s+)$",
    re.IGNORECASE,
)
_IDENTITY_SUFFIX = re.compile(
    r"^\s+(?:surname\b|last\s+name\b|first\s+name\b|family(?:\s+name)?\b)", re.IGNORECASE
)
_TITLE_CASE_NAME = re.compile(r"^\s+[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?\b")


def _family_relation_context(text: str, start: int, end: int) -> bool:
    """Return true only for a directly-determined kinship relation, unless identity cues override it."""
    prefix = text[max(0, start - 48):start]
    suffix = text[end:min(len(text), end + 40)]
    if (_IDENTITY_PREFIX.search(prefix) or _IDENTITY_SUFFIX.search(suffix)
            or _TITLE_CASE_NAME.search(suffix)):
        return False
    # The determiner must be the immediately preceding word (allowing punctuation/whitespace).
    return re.search(r"\b(my|your|his|her|our|their|the)\s+$", prefix, re.IGNORECASE) is not None


def _apply_family_terms_raw(text: str, results: list[Any], values: list[str]) -> list[Any]:
    """Exempt exact SpacyRecognizer spans used as directly-determined kinship terms."""
    terms = {value.casefold() for value in values}
    kept = []
    for result in results:
        metadata = getattr(result, "recognition_metadata", None) or {}
        recognizer_name = metadata.get("recognizer_name") if isinstance(metadata, dict) else None
        exact, start, end = _is_exact_spacy_term(text, result, recognizer_name, terms)
        exempt = exact and _family_relation_context(text, start, end)
        if not exempt:
            kept.append(result)
    return kept


def _candidate_spans(text: str, config: dict[str, Any]) -> list[redaction.Span]:
    analyzer, _ = redaction._redaction_runtime()
    raw = analyzer.analyze(text=text, language="en", entities=None, score_threshold=config["threshold"])
    raw = _apply_allowlist_raw(text, raw, config["allowlist"])
    if "family_terms" in config:
        raw = _apply_family_terms_raw(text, raw, config["family_terms"])
    spans = redaction._filter_results(text, raw, score_threshold=config["threshold"])
    if config["overlap_policy"] == "union":
        return _merge_overlaps(spans)
    return redaction._resolve_native_written_date_overlaps(text, spans)


def score_cases(cases: list[dict[str, Any]], detector: Any, *, diagnostics: bool = False) -> dict[str, Any]:
    totals = Counter()
    by_category: dict[str, Counter] = defaultdict(Counter)
    failures: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    for case in cases:
        text = case["transcript"]
        spans: list[redaction.Span] = detector(text)
        detected = [(span.start, span.end) for span in spans]
        record = {"id": case["id"], "required": Counter(), "preserved": Counter(), "false_positive": 0}
        for annotation in case["annotations"]:
            a, b, kind, category = annotation["start"], annotation["end"], annotation["kind"], annotation["category"]
            hits = [(s, e) for s, e in detected if s < b and e > a]
            if kind == "redact":
                if annotation.get("ignore_separators"):
                    required_positions = [position for position in range(a, b) if text[position].isalnum()]
                    masked_required = sum(any(s <= position < e for s, e in hits) for position in required_positions)
                    full = masked_required == len(required_positions)
                    has_required_hit = masked_required > 0
                    state = "full" if full else "partial" if has_required_hit else "uncovered"
                else:
                    clipped = sorted((max(s, a), min(e, b)) for s, e in hits)
                    covered_to = a
                    for start, end in clipped:
                        if start > covered_to:
                            break
                        covered_to = max(covered_to, end)
                    full = covered_to >= b
                    state = "full" if full else "partial" if hits else "uncovered"
                record["required"][state] += 1
                totals[state] += 1
                by_category[category][state] += 1
                if state != "full":
                    failures.append({"id": case["id"], "kind": "required_pii", "category": category,
                                     "state": state, "offsets": {"start": a, "end": b},
                                     "detections": [{"start": s, "end": e} for s, e in hits]})
            else:
                record["preserved"][category] += 1
                totals["preserve_checked"] += 1
                by_category[category]["preserve_checked"] += 1
                if hits:
                    record["false_positive"] += 1
                    totals["false_positive"] += 1
                    by_category[category]["false_positive"] += 1
                    failures.append({"id": case["id"], "kind": "preserve_false_positive", "category": category,
                                     "offsets": {"start": a, "end": b},
                                     "detections": [{"start": s, "end": e} for s, e in hits]})
        result: dict[str, Any] = {"id": case["id"], "required": dict(record["required"]),
                                  "preserved": dict(record["preserved"]),
                                  "false_positive": record["false_positive"]}
        if diagnostics:
            result["detections"] = [{"start": s.start, "end": s.end, "entity_type": s.entity_type} for s in spans]
        records.append(result)
    return {"totals": dict(totals), "by_category": {k: dict(v) for k, v in sorted(by_category.items())},
            "failures": failures, "cases": records}


def _versions() -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for package in ("presidio-analyzer", "spacy", "PyYAML"):
        try:
            result[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result[package] = None
    try:
        result["en-core-web-sm"] = importlib.metadata.version("en-core-web-sm")
    except importlib.metadata.PackageNotFoundError:
        result["en-core-web-sm"] = None
    return result


def run(corpus_path: Path, output_path: Path, candidate_path: Path | None, diagnostics: bool,
        native_config_path: Path | None = None, legacy_medication_terms: bool = False,
        address_trial: str | None = None) -> None:
    if address_trial not in {None, "baseline", "overlap-only", "street-only", "combined"}:
        raise ValueError("address_trial must be baseline, overlap-only, street-only, or combined")
    cases, corpus_raw = load_corpus(corpus_path)
    config_path = native_config_path or redaction.DEFAULT_CONFIG_PATH
    native_raw = config_path.read_bytes()
    native_config = redaction._load_yaml(config_path)
    prior_config_path = redaction.DEFAULT_CONFIG_PATH
    prior_medication_loader = redaction_policy._native_medication_terms
    prior_street_spans = redaction.native_private_street_spans
    prior_address_overlap_resolver = redaction._resolve_native_address_overlaps
    prior_tldextract = None
    tldextract_module = None
    if address_trial is not None:
        import tldextract as tldextract_module

        prior_tldextract = tldextract_module.extract
    try:
        redaction.DEFAULT_CONFIG_PATH = config_path
        if legacy_medication_terms:
            # The benchmark is a single-process CLI; restore the exact loader object below.
            redaction_policy._native_medication_terms = lambda: frozenset()
        if address_trial is not None:
            tldextract_module.extract = tldextract_module.TLDExtract(suffix_list_urls=(), cache_dir=None)
            if address_trial not in {"street-only", "combined"}:
                redaction.native_private_street_spans = lambda _text, _spans: []
            if address_trial not in {"overlap-only", "combined"}:
                redaction._resolve_native_address_overlaps = lambda spans: spans
        redaction._redaction_runtime.cache_clear()
        base = redaction._detect_with_presidio
        baseline = score_cases(cases, lambda text: base(text, language="en", score_threshold=DEFAULT_THRESHOLD, entities=None).spans,
                               diagnostics=diagnostics)
        candidate_scores = None
        overlay = None
        candidate_raw = None
        if candidate_path:
            candidate_raw = candidate_path.read_bytes()
            overlay = validate_overlay(candidate_raw)
            candidate_scores = score_cases(cases, lambda text: _candidate_spans(text, overlay), diagnostics=diagnostics)
    finally:
        redaction.DEFAULT_CONFIG_PATH = prior_config_path
        redaction_policy._native_medication_terms = prior_medication_loader
        redaction.native_private_street_spans = prior_street_spans
        redaction._resolve_native_address_overlaps = prior_address_overlap_resolver
        if prior_tldextract is not None and tldextract_module is not None:
            tldextract_module.extract = prior_tldextract
        redaction._redaction_runtime.cache_clear()
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "provenance": {"corpus_sha256": _digest(corpus_raw), "native_config_sha256": _digest(native_raw),
                       "native_model": native_config.get("nlp", {}).get("model_name", "en_core_web_sm"),
                       "redaction_service_sha256": _digest(Path(redaction.__file__).read_bytes()),
                       "redaction_policy_sha256": _digest(Path(redaction.__file__).with_name("redaction_policy.py").read_bytes()),
                       "medication_lexicon_sha256": _digest(MEDICATION_ASSET_PATH.read_bytes()),
                       "medication_lexicon_mode": "legacy_four" if legacy_medication_terms else "shipped",
                       "benchmark_harness_sha256": _digest(Path(__file__).read_bytes()),
                       "versions": _versions(), "baseline_threshold": DEFAULT_THRESHOLD,
                       "baseline_overlap_policy": "existing_presidio_app_filter_and_overlap"},
        "baseline": baseline,
    }
    if address_trial is not None:
        report["provenance"]["address_trial"] = address_trial
        report["provenance"]["address_trial_hooks"] = {
            "native_private_street_spans": address_trial in {"street-only", "combined"},
            "_resolve_native_address_overlaps": address_trial in {"overlap-only", "combined"},
        }
        report["provenance"]["tldextract"] = {
            "mode": "offline bundled suffix list", "suffix_list_urls": [], "cache_dir": None,
        }
    if candidate_path and candidate_raw is not None and overlay is not None and candidate_scores is not None:
        report["provenance"]["candidate_overlay_sha256"] = _digest(candidate_raw)
        report["candidate"] = {"overlay": overlay, "overlap_policy_note": (
            "union uses filtered analyzer output; Presidio may already deduplicate contained spans upstream"
            if overlay["overlap_policy"] == "union" else "existing application overlap resolver"),
            "scores": candidate_scores}
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--candidate", type=Path, help="versioned overlay JSON")
    parser.add_argument("--native-config", type=Path, help="pinned native Presidio YAML (defaults to application config)")
    parser.add_argument("--legacy-medication-terms", action="store_true",
                        help="benchmark with only the original four hardcoded native medication terms")
    parser.add_argument("--address-trial", choices=("baseline", "overlap-only", "street-only", "combined"),
                        help="temporarily enable selected native address hooks for a reproducible trial")
    parser.add_argument("--diagnostics", action="store_true", help="include span offsets and entity types")
    args = parser.parse_args(argv)
    try:
        run(args.corpus, args.output, args.candidate, args.diagnostics, args.native_config,
            args.legacy_medication_terms, args.address_trial)
    except (OSError, ValueError, redaction.AppError) as exc:
        print(f"redaction benchmark: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
