#!/usr/bin/env python3
"""Reproduce the released single-worm total-signal/Welch/BH reference.

Animals, not repeated injections, are the statistical replicates. This reference
implements one authored analysis route; it does not certify that every dataset
should be recentered or that alternative normalizations are invalid.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
from scipy import stats

CONTROL = tuple(f"W{index}_Con" for index in range(1, 11))
HEATSHOCK = tuple(f"W{index}_HS" for index in range(1, 11))
ANIMALS = CONTROL + HEATSHOCK
MIN_ANIMALS = 6
FDR_THRESHOLD = 0.05
TARGET = "Q19680"


def checked_header(raw: bytes, label: str) -> list[str]:
    header = next(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter="\t"), [])
    duplicates = [name for name, count in Counter(header).items() if count > 1]
    if duplicates:
        raise ValueError(f"Duplicate {label} columns: {duplicates}")
    return header


def validate_design(raw: bytes) -> dict:
    checked_header(raw, "design-table")
    frame = pd.read_csv(io.BytesIO(raw), sep="\t", dtype=str, keep_default_na=False)
    if not {"Name", "Fraction", "Experiment"} <= set(frame.columns):
        raise ValueError("Design requires Name, Fraction and Experiment columns")
    if frame.empty or frame["Name"].eq("").any() or frame["Name"].duplicated().any():
        raise ValueError("Design must contain unique nonempty raw file names")
    if set(frame["Experiment"]) != set(ANIMALS):
        raise ValueError("Design must map exactly ten control and ten heat-shocked animals")
    fractions = pd.to_numeric(frame["Fraction"], errors="raise").to_numpy(dtype=float)
    if not np.isfinite(fractions).all() or (fractions < 1).any() or (fractions != np.floor(fractions)).any():
        raise ValueError("Fractions must be positive integer injection labels")
    return {"raw_files": len(frame), "injections_per_animal": dict(Counter(frame["Experiment"])),
            "biological_replicates_per_group": 10, "paired": False,
            "interpretation": "Per-animal intensities already aggregate injections; W-index labels do not pair animals"}


def adjust_bh(pvalues: np.ndarray) -> np.ndarray:
    if not np.isfinite(pvalues).all():
        raise ValueError("Non-finite Welch p-values; investigate constant or invalid rows")
    return stats.false_discovery_control(pvalues, method="bh")


def analyze(table: Path, design: Path, output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty")
    table_raw, design_raw = table.read_bytes(), design.read_bytes()
    layout = validate_design(design_raw)
    columns = ["Intensity " + animal for animal in ANIMALS]
    required = {"Protein IDs", "Fasta headers", "Reverse", "Contaminant", *columns}
    header = checked_header(table_raw, "protein-table")
    if not required <= set(header):
        raise ValueError(f"Missing protein-table columns: {sorted(required - set(header))}")
    actual = {column for column in header if re.fullmatch(r"Intensity W\d+_(?:Con|HS)", column)}
    if actual != set(columns):
        raise ValueError("Protein table must have exactly the twenty design intensity columns")
    frame = pd.read_csv(io.BytesIO(table_raw), sep="\t", usecols=list(required),
                        dtype={name: str for name in ("Protein IDs", "Fasta headers", "Reverse", "Contaminant")})
    for flag in ("Reverse", "Contaminant"):
        if not frame[flag].fillna("").isin(("", "+")).all():
            raise ValueError(f"Unknown {flag} flag")
    headers = frame["Fasta headers"].fillna("")
    worm = (frame["Reverse"].ne("+") & frame["Contaminant"].ne("+") &
            headers.str.contains("_CAEEL", regex=False) & ~headers.str.contains("_ECOLI", regex=False))
    selected = frame.loc[worm].copy()
    if selected.empty or selected["Protein IDs"].isna().any() or selected["Protein IDs"].eq("").any():
        raise ValueError("No valid C. elegans protein groups")
    if selected["Protein IDs"].duplicated().any():
        raise ValueError("C. elegans protein group identifiers must be unique")
    values = selected[columns].apply(pd.to_numeric, errors="raise").to_numpy(dtype=float, copy=True)
    if np.isinf(values).any() or (values[np.isfinite(values)] < 0).any():
        raise ValueError("Intensities must be non-negative finite values or missing")
    values[values == 0] = np.nan
    totals = np.nansum(values, axis=0)
    if not np.isfinite(totals).all() or (totals <= 0).any():
        raise ValueError("Every animal must have a positive C. elegans intensity total")
    logs = np.log2(values / totals)
    n_control = np.isfinite(logs[:, :10]).sum(axis=1)
    n_heatshock = np.isfinite(logs[:, 10:]).sum(axis=1)
    tested = (n_control >= MIN_ANIMALS) & (n_heatshock >= MIN_ANIMALS)
    if not tested.any():
        raise ValueError("No groups satisfy the six-of-ten coverage filter")
    test_logs = logs[tested]
    pvalues = np.asarray(stats.ttest_ind(test_logs[:, 10:], test_logs[:, :10],
        axis=1, nan_policy="omit", equal_var=False).pvalue, dtype=float)
    qvalues = adjust_bh(pvalues)
    change = np.nanmean(test_logs[:, 10:], axis=1) - np.nanmean(test_logs[:, :10], axis=1)
    tested_frame = selected.loc[tested].copy()
    target = tested_frame["Protein IDs"].eq(TARGET).to_numpy()
    if int(target.sum()) != 1:
        raise ValueError("Expected one quantified Q19680 group in the tested panel")
    answer = {"n_decreased": int(((qvalues < FDR_THRESHOLD) & (change < 0)).sum()),
              "log2_fold_change": float(change[target][0])}
    report = {"input_sha256": hashlib.sha256(table_raw).hexdigest(),
              "design_sha256": hashlib.sha256(design_raw).hexdigest(), "layout": layout,
              "protein_table_rows": len(frame), "worm_groups": len(selected), "tested_groups": int(tested.sum()),
              "increased_groups": int(((qvalues < FDR_THRESHOLD) & (change > 0)).sum()),
              "complete_twenty_animal_groups": int(np.isfinite(logs).all(axis=1).sum()),
              "median_log2_fold_change": float(np.median(change)),
              "minimum_coverage_per_group": MIN_ANIMALS, "fdr_threshold": FDR_THRESHOLD,
              "normalization": "Intensity divided by each animal's total C. elegans signal, then log2",
              "statistics": "Unpaired Welch t-tests; BH across all coverage-qualified groups; no imputation",
              "reference": "eval-228964/tests/task.json total-signal reference",
              "limitations": ["One authored normalization route; not a universal rule against global shifts",
                  "Injection aggregation is inherited from the supplied protein table, not recomputed from raw spectra",
                  "Statistics reproduce the reference; they do not independently establish biological ground truth"]}
    output.mkdir(parents=True, exist_ok=True)
    (output / "analysis_output.json").write_text(json.dumps(answer, indent=2, allow_nan=False) + "\n")
    (output / "analysis_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    tested_frame["control_coverage"] = n_control[tested]
    tested_frame["heatshock_coverage"] = n_heatshock[tested]
    tested_frame["log2_fold_change"] = change
    tested_frame["pvalue"] = pvalues
    tested_frame["qvalue"] = qvalues
    tested_frame[["Protein IDs", "control_coverage", "heatshock_coverage", "log2_fold_change", "pvalue", "qvalue"]].to_csv(
        output / "protein_evidence.csv", index=False)
    pd.DataFrame({"animal": ANIMALS, "total_worm_intensity": totals,
                  "quantified_worm_groups": np.isfinite(values).sum(axis=0),
                  "injections": [layout["injections_per_animal"][animal] for animal in ANIMALS]}).to_csv(
        output / "animal_evidence.csv", index=False)
    selected.loc[~tested, ["Protein IDs"]].assign(control_coverage=n_control[~tested],
        heatshock_coverage=n_heatshock[~tested]).to_csv(output / "coverage_exclusions.csv", index=False)
    return {"answer": answer, "report": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("table", type=Path)
    parser.add_argument("--design", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = analyze(args.table, args.design, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Worm reference failed: {exc}\n")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
