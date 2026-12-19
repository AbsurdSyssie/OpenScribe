#!/usr/bin/env python3
"""Aggregate-only synthetic benchmark for native medicine/name collisions.

Run against a source tree with --repo. Output includes counters and opaque case
hashes only; synthetic transcript text and medicine terms are never reported.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import sys
from pathlib import Path
from typing import Any


def _case_key(kind: str, text: str) -> str:
    return hashlib.sha256((kind + "\0" + text.casefold()).encode("utf-8")).hexdigest()[:16]


def _covered_chars(spans: list[Any], start: int, end: int) -> int:
    """Count uniquely covered label characters, clipping and merging spans."""
    intervals = sorted(
        (max(start, span.start), min(end, span.end))
        for span in spans if span.start < end and span.end > start
    )
    covered = 0
    right = start
    for left, finish in intervals:
        if finish <= right:
            continue
        covered += finish - max(left, right)
        right = finish
    return covered


def _coverage_state(covered: int, total: int) -> str:
    return "full" if covered == total else "partial" if covered else "uncovered"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="OpenScribe source tree")
    parser.add_argument("--output", required=True, type=Path, help="Aggregate JSON output")
    parser.add_argument("--compare-baseline", type=Path, help="Prior report for per-case coverage regression counts")
    args = parser.parse_args()
    repo = args.repo.resolve()
    sys.path.insert(0, str(repo))  # Must precede installed/editable app packages.

    from app.services import redaction

    if repo not in Path(redaction.__file__).resolve().parents:
        raise RuntimeError("redaction module did not load from --repo")

    medicine_path = repo / "app/redaction/medications.json"
    medicine_bytes = medicine_path.read_bytes()
    medicine_data = json.loads(medicine_bytes)
    terms: list[str] = []
    seen: set[str] = set()
    for key in ("generic", "contextual"):
        for value in medicine_data.get(key, []):
            term = value.strip() if isinstance(value, str) else ""
            if term and term.casefold() not in seen:
                seen.add(term.casefold())
                terms.append(term)

    frames = {
        "patient_takes_daily": lambda term: f"Patient takes {term} daily.",
        "first_person_each_morning": lambda term: f"I take {term} each morning.",
        "prescribed": lambda term: f"We prescribed {term}.",
        "medication_label": lambda term: f"Medication: {term}",
    }
    records: dict[str, dict[str, int]] = {}
    frame_counts: dict[str, dict[str, int]] = {}

    def detect(text: str) -> list[Any]:
        return redaction._detect_with_presidio(
            text, language="en", score_threshold=0.35, entities=None
        ).spans

    for frame, build in frames.items():
        full = partial = none = 0
        for term in terms:
            text = build(term)
            start = text.index(term)
            covered = _covered_chars(detect(text), start, start + len(term))
            state = _coverage_state(covered, len(term))
            # A span over the medicine mention is a preservation FP in this frame.
            full += state == "full"
            partial += state == "partial"
            none += state == "uncovered"
        if full + partial + none != len(terms):
            raise RuntimeError("medicine frame counters do not match denominator")
        frame_counts[frame] = {"cases": len(terms), "overlap_fp_full": full,
                               "overlap_fp_partial": partial, "overlap_fp_total": full + partial,
                               "no_overlap": none}

    identity_counts = {"cases": len(terms), "full": 0, "partial": 0, "uncovered": 0}
    for term in terms:
        text = f"My name is {term}."
        start = text.index(term)
        covered = _covered_chars(detect(text), start, start + len(term))
        state = _coverage_state(covered, len(term))
        identity_counts[state] += 1
        records[_case_key("name", text)] = {"covered_chars": covered, "label_chars": len(term)}

    compound_counts: dict[str, dict[str, int]] = {}
    for compound in ("oxygen", "nitrogen"):
        counts = {"cases": 5, "medication_frames_overlap": 0, "identity_full": 0,
                  "identity_partial": 0, "identity_uncovered": 0}
        texts = [build(compound) for build in frames.values()]
        texts.append(f"My name is {compound.title()}.")
        for index, text in enumerate(texts):
            start = text.casefold().index(compound)
            covered = _covered_chars(detect(text), start, start + len(compound))
            state = _coverage_state(covered, len(compound))
            if index < 4:
                counts["medication_frames_overlap"] += state != "uncovered"
            else:
                counts[{"full": "identity_full", "partial": "identity_partial", "uncovered": "identity_uncovered"}[state]] += 1
                records[_case_key("name", text)] = {"covered_chars": covered, "label_chars": len(compound)}
        compound_counts[compound] = counts

    mixed_cases = [
        ("Patient: My daughter Senna takes metformin daily.", "Senna", "metformin"),
        ("Clinician: Dr Senna prescribed sertraline.", "Senna", "sertraline"),
        ("Patient: My brother Oxygen takes Ventolin daily.", "Oxygen", "Ventolin"),
        ("Patient: Nitrogen Smith takes ibuprofen each morning.", "Nitrogen Smith", "ibuprofen"),
    ]
    mixed_counts = {"cases": len(mixed_cases), "name_full": 0, "name_partial": 0,
                    "name_uncovered": 0, "medicine_overlap": 0}
    for text, name, medicine in mixed_cases:
        spans = detect(text)
        name_start = text.index(name)
        name_covered = _covered_chars(spans, name_start, name_start + len(name))
        state = _coverage_state(name_covered, len(name))
        mixed_counts[{"full": "name_full", "partial": "name_partial", "uncovered": "name_uncovered"}[state]] += 1
        records[_case_key("mixed", text)] = {"covered_chars": name_covered, "label_chars": len(name)}
        med_start = text.index(medicine)
        mixed_counts["medicine_overlap"] += _covered_chars(spans, med_start, med_start + len(medicine)) > 0

    report: dict[str, Any] = {
        "schema_version": 2,
        "native_adapter": "native_presidio",
        "threshold": 0.35,
        "shipped_term_count": len(terms),
        "medicine_list_sha256": hashlib.sha256(medicine_bytes).hexdigest(),
        "presidio_analyzer_version": importlib.metadata.version("presidio-analyzer"),
        "spacy_version": importlib.metadata.version("spacy"),
        "frames": frame_counts,
        "name_collisions": identity_counts,
        "oxygen_nitrogen_controls": compound_counts,
        "mixed_controls": mixed_counts,
        "case_coverage": records,
    }
    if args.compare_baseline:
        baseline = json.loads(args.compare_baseline.read_text(encoding="utf-8"))
        if baseline.get("schema_version") != report["schema_version"]:
            raise ValueError("baseline report schema does not match; rerun baseline")
        old = baseline.get("case_coverage", {})
        if not isinstance(old, dict) or not all(
            isinstance(value, dict) and type(value.get("covered_chars")) is int
            and type(value.get("label_chars")) is int and value["label_chars"] > 0
            for value in old.values()
        ):
            raise ValueError("baseline report has invalid per-case coverage data")
        old_keys, new_keys = set(old), set(records)
        shared = old_keys & new_keys
        regressions = improvements = unchanged = 0
        for key in shared:
            old_case, new_case = old[key], records[key]
            old_fraction = old_case["covered_chars"] / old_case["label_chars"]
            new_fraction = new_case["covered_chars"] / new_case["label_chars"]
            if new_fraction < old_fraction:
                regressions += 1
            elif new_fraction > old_fraction:
                improvements += 1
            else:
                unchanged += 1
        report["comparison"] = {
            "shared_required_cases": len(shared),
            "baseline_only_cases": len(old_keys - new_keys),
            "candidate_only_cases": len(new_keys - old_keys),
            "case_sets_match": old_keys == new_keys,
            "coverage_regressions": regressions,
            "coverage_improvements": improvements,
            "unchanged": unchanged,
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = {key: value for key, value in report.items() if key != "case_coverage"}
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
