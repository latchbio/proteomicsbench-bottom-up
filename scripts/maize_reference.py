#!/usr/bin/env python3
"""Reproduce the released maize reference from MaxQuant tables, with evidence.

Implements the rule in eval-243826/tests/task.json. It does not rescore spectra,
prove rare-cleavage chemistry, or uniquely relocate ambiguous modifications.
Only Python's standard library is required.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import zipfile

TARGETS = ("GRMZM2G318780_P02", "GRMZM2G067225_P01")


def gg_positions(modified: str, sequence: str) -> list[int]:
    raw = modified.strip("_")
    if not re.fullmatch(r"(?:\([^()]+\))*(?:[A-Z](?:\([^()]+\))*)+", raw):
        raise ValueError("Malformed modification string")
    plain = re.sub(r"\((?!gl\))[^)]*\)", "", raw)
    if not re.fullmatch(r"(?:[A-Z](?:\(gl\))?)+", plain):
        raise ValueError("Malformed modification string")
    tokens = re.findall(r"[A-Z](?:\(gl\))?", plain)
    if "".join(token[0] for token in tokens) != sequence:
        raise ValueError("Modified sequence does not reconstruct peptide sequence")
    return [index for index, token in enumerate(tokens) if token.endswith("(gl)")]


def classify(site: dict, evidence: dict[int, dict]) -> dict:
    """Keep mixed/internal and protein-terminal evidence; report unmatched sites."""
    window = site["Sequence window"].split(";")[0]
    if len(window) != 31:
        raise ValueError("Expected a 31-residue site sequence window")
    ids = [int(value) for value in site["Evidence IDs"].split(";") if value]
    if not ids:
        raise ValueError("Site has no supporting evidence IDs")
    internal = terminal = matched = 0
    for identifier in ids:
        row = evidence[identifier]
        sequence = row["Sequence"]
        for position in gg_positions(row["Modified sequence"], sequence):
            start = 15 - position
            if all(not 0 <= start + offset < 31 or window[start + offset] == amino
                   for offset, amino in enumerate(sequence)):
                matched += 1
                terminal += position == len(sequence) - 1
                internal += position != len(sequence) - 1
                break
    protein_terminal = window[16] == "_"
    drop = not protein_terminal and terminal > 0 and internal == 0
    return {"drop": drop, "protein_terminal": protein_terminal,
            "matched_evidence": matched, "internal_gg_evidence": internal,
            "terminal_gg_evidence": terminal, "unmatched_evidence": len(ids) - matched}


def table(archive: zipfile.ZipFile, filename: str, required: set[str]):
    matches = [name for name in archive.namelist() if Path(name).name == filename]
    if len(matches) != 1:
        raise ValueError(f"Expected one {filename}, found {len(matches)}")
    with archive.open(matches[0]) as stream:
        reader = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig"), delimiter="\t")
        if not required <= set(reader.fieldnames or []):
            raise ValueError(f"{filename} missing columns: {sorted(required - set(reader.fieldnames or []))}")
        yield from reader


def analyze(path: Path, output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty")
    with path.open("rb") as stream:
        input_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    with zipfile.ZipFile(path) as archive:
        sites = []
        site_columns = {"Reverse", "Potential contaminant", "Localization prob", "Sequence window",
                        "Evidence IDs", "Protein", "Position", "id"}
        total_rows = 0
        for row in table(archive, "GlyGly (K)Sites.txt", site_columns):
            total_rows += 1
            if row["Reverse"] == "+" or row["Potential contaminant"] == "+":
                continue
            probability = float(row["Localization prob"]) if row["Localization prob"] else math.nan
            if math.isfinite(probability) and probability >= 0.75:
                sites.append(row)
        needed = {int(value) for row in sites for value in row["Evidence IDs"].split(";") if value}
        evidence = {}
        for row in table(archive, "evidence.txt", {"id", "Sequence", "Modified sequence"}):
            identifier = int(row["id"])
            if identifier in needed:
                if identifier in evidence:
                    raise ValueError(f"Duplicate evidence ID: {identifier}")
                evidence[identifier] = row
        if missing := needed - evidence.keys():
            raise ValueError(f"Missing {len(missing)} supporting evidence rows")
    decisions = [{"site_id": row["id"], "protein": row["Protein"],
                  "position": row["Position"], **classify(row, evidence)} for row in sites]
    keep = [row for row in decisions if not row["drop"]]
    answer = {"site_count": len(keep)}
    for target in TARGETS:
        answer[target] = sorted({f"K{int(row['position'])}" for row in keep if row["protein"] == target},
                                key=lambda value: int(value[1:]))
    report = {"input_sha256": input_hash, "table_rows": total_rows,
              "confident_nondecoy_noncontaminant_rows": len(sites),
              "dropped_terminal_only_rows": sum(row["drop"] for row in decisions),
              "kept_protein_terminal_rows": sum(row["protein_terminal"] for row in keep),
              "kept_mixed_evidence_rows": sum(row["terminal_gg_evidence"] > 0 and
                                               row["internal_gg_evidence"] > 0 for row in keep),
              "unmatched_evidence_count": sum(row["unmatched_evidence"] for row in decisions),
              "sites_without_matched_evidence": sum(row["matched_evidence"] == 0 for row in decisions),
              "reference": "eval-243826/tests/task.json, GT derivation; first sequence window",
              "limitations": ["No spectra or FASTA rescoring; reported positions are used",
                              "Cleavage constraint follows released task's scientific assumptions",
                              "Unmatched evidence is reported, not silently treated as proof",
                              "No automatic relocation to an unproven internal lysine"]}
    output.mkdir(parents=True, exist_ok=True)
    (output / "analysis_output.json").write_text(json.dumps(answer, indent=2) + "\n")
    (output / "analysis_report.json").write_text(json.dumps(report, indent=2) + "\n")
    with (output / "site_evidence.csv").open("w", newline="") as stream:
        columns = ["site_id", "protein", "position", "drop", "protein_terminal", "matched_evidence",
                   "internal_gg_evidence", "terminal_gg_evidence", "unmatched_evidence"]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(decisions)
    return {"answer": answer, "report": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = analyze(args.archive, args.output)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Reference analysis failed: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
