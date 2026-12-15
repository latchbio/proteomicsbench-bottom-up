#!/usr/bin/env python3
"""Reproduce eval-238356's four documented quantification sensitivity routes.

This implements the released reference, not a new search/FDR calibration or
independent proof of the challenged MS1 feature's peptide identity.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import math
from pathlib import Path

CONDITIONS = ("128C", "132C", "4IEA", "DMSO")
FEATURE = "TEAESWYQTK"
MAX_FIELD_BYTES = 16 * 1024 * 1024  # Published MS/MS IDs field is 151,079 characters.


def number(value: str, *, missing: bool = False) -> float:
    if missing and value in ("", "NA", "NaN", "nan"):
        return math.nan
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("Expected a finite non-negative numeric value")
    return result


def load(path: Path, data: bytes | None = None) -> list[dict]:
    columns = [f"Intensity {condition}{index}" for condition in CONDITIONS for index in (1, 2, 3)]
    required = {"id", "Sequence", "Proteins", "Potential contaminant", "Reverse", "Score", "PEP", "Intensity", *columns}
    previous = csv.field_size_limit(MAX_FIELD_BYTES)
    try:
        with io.StringIO((path.read_bytes() if data is None else data).decode("utf-8-sig"), newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            duplicates = [name for name, count in Counter(reader.fieldnames or []).items() if count > 1]
            if duplicates:
                raise ValueError(f"Duplicate peptide-table columns: {duplicates}")
            if not required <= set(reader.fieldnames or []):
                raise ValueError(f"Missing columns: {sorted(required - set(reader.fieldnames or []))}")
            actual = {name for name in reader.fieldnames if name.startswith("Intensity ")}
            if actual != set(columns):
                raise ValueError("Expected exactly three intensity runs per documented condition")
            raw = list(reader)
    finally:
        csv.field_size_limit(previous)
    if not raw:
        raise ValueError("Empty peptide table")
    rows, identifiers = [], set()
    for row in raw:
        if None in row or any(row.get(column) is None for column in required):
            raise ValueError("Malformed peptide table row")
        if row["id"] in identifiers or not row["id"]:
            raise ValueError("Peptide row IDs must be present and unique")
        identifiers.add(row["id"])
        if row["Reverse"] not in ("", "+") or row["Potential contaminant"] not in ("", "+"):
            raise ValueError("Unknown reverse/contaminant flag")
        if row["Reverse"] == "+":
            raise ValueError("This published reference assumes the export has no reverse rows")
        if not row["Sequence"] or not row["Proteins"]:
            raise ValueError("Peptide sequence and protein assignment are required")
        pep = number(row["PEP"], missing=True)
        # This deliberately permissive export contains PEP > 1. Preserve the
        # authored numeric cuts and report these values rather than clamp them.
        rows.append({"id": row["id"], "sequence": row["Sequence"], "proteins": row["Proteins"],
                     "contaminant": row["Potential contaminant"] == "+",
                     "score": number(row["Score"], missing=True), "pep": pep,
                     "total_intensity": number(row["Intensity"]),
                     "intensities": {condition: math.fsum(number(row[f"Intensity {condition}{index}"])
                        for index in (1, 2, 3)) for condition in CONDITIONS}})
    features = [row for row in rows if row["sequence"] == FEATURE]
    if len(features) != 1 or not features[0]["contaminant"]:
        raise ValueError("Expected one contaminant-assigned challenged MS1 feature row")
    return rows


def shares(rows: list[dict], route: str, mode: str) -> dict:
    if route not in ("score", "pep", "all") or mode not in ("drop", "move", "keep"):
        raise ValueError("Unknown sensitivity route")
    selected = [row for row in rows if route == "all" or
                (row["score"] >= 40 if route == "score" else row["pep"] < 0.01)]
    result = {}
    for condition in CONDITIONS:
        contaminant = math.fsum(row["intensities"][condition] for row in selected
            if row["contaminant"] and (mode == "keep" or row["sequence"] != FEATURE))
        target = math.fsum(row["intensities"][condition] for row in selected if not row["contaminant"])
        if mode == "move":
            # Match the authored snippet: reassign the raw feature even when
            # score filtering removed its peptide identification.
            target += math.fsum(row["intensities"][condition] for row in rows if row["sequence"] == FEATURE)
        if contaminant + target <= 0:
            raise ValueError(f"No quantified signal for {condition} in {route}/{mode}")
        result[condition] = 100 * contaminant / (contaminant + target)
    return result


def analyze(path: Path, output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty")
    raw = path.read_bytes()
    rows = load(path, raw)
    variants = {f"{route}_{mode}": shares(rows, route, mode)
                for route in ("score", "pep") for mode in ("drop", "move")}
    groups = {}
    for row in rows:
        if row["contaminant"] and row["score"] >= 40:
            groups.setdefault(row["proteins"], []).append(row["total_intensity"])
    ranking = sorted(((math.fsum(values), group) for group, values in groups.items()), reverse=True)
    if not ranking or ranking[0][0] <= 0 or (len(ranking) > 1 and ranking[0][0] == ranking[1][0]):
        raise ValueError("Top contaminant is not uniquely determined")
    top = ranking[0][1].removeprefix("CON__")
    if ";" in top:
        raise ValueError("Top contaminant protein group does not identify a unique accession")
    bounds = {condition: {"minimum": min(v[condition] for v in variants.values()),
                         "maximum": max(v[condition] for v in variants.values())} for condition in CONDITIONS}
    answer = {f"pct_{condition}": round((bounds[condition]["minimum"] + bounds[condition]["maximum"]) / 2, 1)
              for condition in CONDITIONS}
    answer["top_contaminant"] = top
    digest = hashlib.sha256(raw).hexdigest()
    report = {"input_sha256": digest, "peptide_rows": len(rows),
              "contaminant_rows": sum(row["contaminant"] for row in rows),
              "score_selected_rows": sum(row["score"] >= 40 for row in rows),
              "pep_selected_rows": sum(row["pep"] < 0.01 for row in rows),
              "pep_above_one_rows": sum(row["pep"] > 1 for row in rows),
              "variants": variants, "valid_ranges": bounds,
              "unfiltered_baseline": shares(rows, "all", "keep"),
              "pep_feature_kept_baseline": shares(rows, "pep", "keep"),
              "top_contaminant_group": ranking[0][1],
              "reference": "eval-238356/tests/task.json: four-route midpoint calculation",
              "limitations": ["Score/PEP cuts are reference variants, not a newly calibrated 1% FDR",
                  "Out-of-range deposited PEP values are reported; they are not clamped or treated as calibrated probabilities",
                  "Feature reassignment follows the authored task interpretation; no spectra re-search",
                  "Technical injections are summed within conditions, not biological replicates"]}
    output.mkdir(parents=True, exist_ok=True)
    (output / "analysis_output.json").write_text(json.dumps(answer, indent=2, allow_nan=False) + "\n")
    (output / "analysis_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    with (output / "peptide_evidence.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["id", "sequence", "proteins", "contaminant", "score", "pep",
            "total_intensity", "score_selected", "pep_selected", "challenged_feature", *CONDITIONS])
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in ("id", "sequence", "proteins", "contaminant", "score", "pep", "total_intensity")} |
                {"score_selected": row["score"] >= 40, "pep_selected": row["pep"] < 0.01,
                 "challenged_feature": row["sequence"] == FEATURE} | row["intensities"])
    return {"answer": answer, "report": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("table", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = analyze(args.table, args.output)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f"Contaminant reference failed: {exc}\n")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
