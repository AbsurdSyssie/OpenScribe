#!/usr/bin/env python3
"""Build the offline medication redaction vocabulary from NHSBSA and dm+d data."""
from __future__ import annotations

import argparse
import json
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PCA = ROOT / "plans/redaction-work/source-data/pca_summary_tables_2025_26_v001.xlsx"
DMD = ROOT / "plans/redaction-work/dm+d/nhsbsa_dmd_10.2.0_20261019000001.zip"
OUTPUT = ROOT / "app/redaction/medications.json"
SS_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def pca_rows(path: Path) -> list[tuple[str, str, str, int]]:
    """Read Chemical_Substances via streamed-in-memory OOXML; no spreadsheet dependency."""
    with zipfile.ZipFile(path) as book:
        strings_root = ET.fromstring(book.read("xl/sharedStrings.xml"))
        strings = ["".join(item.itertext()) for item in strings_root]
        root = ET.fromstring(book.read(_sheet_path(book, "Chemical_Substances")))
        rows: list[tuple[str, str, str, int]] = []
        for row in root.iter(f"{{{SS_NS}}}row"):
            if int(row.attrib.get("r", "0")) < 5:
                continue
            cells: dict[str, str] = {}
            for cell in row.findall(f"{{{SS_NS}}}c"):
                col = re.match(r"[A-Z]+", cell.attrib["r"]).group()
                value = cell.find(f"{{{SS_NS}}}v")
                raw = value.text if value is not None else ""
                if cell.attrib.get("t") == "s" and raw:
                    raw = strings[int(raw)]
                cells[col] = raw
            chapter, code = cells.get("H", ""), cells.get("B", "")
            name, count = cells.get("C", ""), cells.get("J", "")
            if chapter in {f"{i:02}" for i in range(1, 16)} and name and count:
                rows.append((code, chapter, name, int(float(count))))
        return rows


def pca_snomed_crosswalk(path: Path) -> dict[str, set[str]]:
    """Map BNF chemical codes to local dm+d product SNOMED identifiers."""
    with zipfile.ZipFile(path) as book:
        strings_root = ET.fromstring(book.read("xl/sharedStrings.xml"))
        strings = ["".join(item.itertext()) for item in strings_root]
        root = ET.fromstring(book.read(_sheet_path(book, "SNOMED_Codes")))
        result: dict[str, set[str]] = defaultdict(set)
        for row in root.iter(f"{{{SS_NS}}}row"):
            if int(row.attrib.get("r", "0")) < 6:
                continue
            cells: dict[str, str] = {}
            for cell in row.findall(f"{{{SS_NS}}}c"):
                col = re.match(r"[A-Z]+", cell.attrib["r"]).group()
                value = cell.find(f"{{{SS_NS}}}v")
                raw = value.text if value is not None else ""
                if cell.attrib.get("t") == "s" and raw:
                    raw = strings[int(raw)]
                cells[col] = raw
            chapter, chem_code, snomed = cells.get("O", ""), cells.get("I", ""), cells.get("D", "")
            if chapter in {f"{i:02}" for i in range(1, 16)} and chem_code and snomed:
                result[chem_code].add(snomed)
        return result


def _sheet_path(book: zipfile.ZipFile, name: str) -> str:
    workbook = ET.fromstring(book.read("xl/workbook.xml"))
    rels = ET.fromstring(book.read("xl/_rels/workbook.xml.rels"))
    targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels}
    sheet = next(s for s in workbook.find(f"{{{SS_NS}}}sheets") if s.attrib["name"] == name)
    target = targets[sheet.attrib[f"{{{REL_NS}}}id"]]
    return target.lstrip("/") if target.startswith("/") else "xl/" + target


def _release_file(archive: zipfile.ZipFile, prefix: str) -> str:
    return next(name for name in archive.namelist()
                if name.startswith(prefix) and name.endswith(".xml"))


def vtm_names(path: Path) -> set[str]:
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read(_release_file(archive, "f_vtm2_")))
    return {name for item in root.iter() if item.tag == "VTM"
            if (name := item.findtext("NM"))}


def build(pca_path: Path, dmd_path: Path) -> tuple[list[str], list[str], list[tuple[str, int]], dict[str, str]]:
    canonical: dict[str, set[str]] = defaultdict(set)
    for name in vtm_names(dmd_path):
        canonical[norm(name)].add(name)
    # Resolve presentation SNOMED codes through dm+d AMPs/VMPs to VTMs.
    with zipfile.ZipFile(dmd_path) as archive:
        root = ET.fromstring(archive.read(_release_file(archive, "f_vmp2_")))
        vmp_vtm = {x.findtext("VPID"): x.findtext("VTMID") for x in root.find("VMPS")}
        root = ET.fromstring(archive.read(_release_file(archive, "f_amp2_")))
        amp_vmp = {x.findtext("APID"): x.findtext("VPID") for x in root.find("AMPS") if x.findtext("VPID")}
    # The bonus BNF ZIP was inspected: its BNF codes are paragraph-level, so
    # the product-level bridge comes from PCA SNOMED Codes and the core dm+d IDs.
    with zipfile.ZipFile(dmd_path) as archive:
        vtm_root = ET.fromstring(archive.read(_release_file(archive, "f_vtm2_")))
    vtm_id_name = {x.findtext("VTMID"): x.findtext("NM").strip()
                   for x in vtm_root if x.findtext("VTMID") and x.findtext("NM", "").strip()}
    crosswalk: dict[str, set[str]] = defaultdict(set)
    for chem_code, snomed_codes in pca_snomed_crosswalk(pca_path).items():
        for snomed in snomed_codes:
            vpid = snomed if snomed in vmp_vtm else amp_vmp.get(snomed)
            vtm_id = vmp_vtm.get(vpid)
            if vtm_id in vtm_id_name:
                crosswalk[chem_code].add(vtm_id_name[vtm_id])
    # Rank the official Chemical_Substances totals, joining a code to one
    # canonical VTM. An exact canonical name takes precedence; otherwise the
    # PCA product-to-VTM crosswalk must resolve the chemical code uniquely.
    totals: dict[str, int] = defaultdict(int)
    resolved: dict[str, str] = {}
    for code, _chapter, bnf_name, items in pca_rows(pca_path):
        exact = canonical.get(norm(bnf_name), set())
        options = exact if len(exact) == 1 else crosswalk.get(code, set())
        if len(options) == 1:
            target = next(iter(options))
            totals[target] += items
            resolved[code] = target
    ranked = sorted(totals.items(), key=lambda pair: (-pair[1], pair[0].casefold(), pair[0]))
    generic = [name for name, _ in ranked[:500]]
    if len(generic) != 500 or len({x.casefold() for x in generic}) != 500:
        raise ValueError(f"Need 500 distinct exact-linked generic names; found {len(generic)}")
    # These are exact named dm+d trade-family labels (bonus release 10.2.0).
    # `valproate` is a verified literal patient-facing medicine term; it is a
    # contextual alias, never a rewrite to a particular valproate salt.
    contextual = ["Augmentin", "Calpol", "Eliquis", "Nurofen", "Panadol", "valproate", "Ventolin"]
    return generic, contextual, ranked, resolved


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pca", type=Path, default=PCA)
    parser.add_argument("--dmd", type=Path, default=DMD)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    generic, contextual, ranked, resolved = build(args.pca, args.dmd)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"generic": generic, "contextual": contextual},
                                     ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(generic)} distinct generic names, {len(contextual)} contextual terms")
    print("Top: " + ", ".join(f"{n} ({count:,})" for n, count in ranked[:5]))
    print(f"500th: {ranked[499][0]} ({ranked[499][1]:,})")
    print(f"Resolved BNF chemical codes: {len(resolved)}")


if __name__ == "__main__":
    main()
