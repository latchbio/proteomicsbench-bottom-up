#!/usr/bin/env python3
"""Validate public samples using their unchanged, vendored verifier.

This is a host-side grader smoke test, not a Harbor sandbox or benchmark run.
No model calls or scientific analysis are performed by this script.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ("eval-228964", "eval-238356", "eval-243826")
MANIFEST = Path(__file__).with_name("sample_manifest.json")


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def strict_json(path: Path, raw: bytes | None = None) -> dict:
    def reject_constant(value: str) -> None:
        raise ValueError(f"Non-finite JSON constant: {value}")

    def unique_keys(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    value = json.loads(path.read_bytes() if raw is None else raw, parse_constant=reject_constant,
                       object_pairs_hook=unique_keys)
    if not isinstance(value, dict):
        raise ValueError("Answer/task must be a JSON object")
    # JSON permits exponents that Python parses as infinity (e.g. 1e999).
    def check(node: object) -> None:
        if isinstance(node, float) and not math.isfinite(node):
            raise ValueError("Non-finite JSON number")
        if isinstance(node, dict):
            for child in node.values():
                check(child)
        elif isinstance(node, list):
            for child in node:
                check(child)
    check(value)
    return value


def sample_dir(sample: str, root: Path = ROOT) -> Path:
    if sample not in SAMPLES:
        raise ValueError(f"Unknown public sample: {sample}")
    return root / "sample_evals" / sample


def preflight(root: Path = ROOT, *, require_data: bool = False) -> dict:
    """Check published source hashes and answer paths without importing graders."""
    manifest = json.loads(MANIFEST.read_text())
    errors, missing_data = [], []
    for relative, expected in manifest["files"].items():
        path = root / relative
        is_data = "/environment/task_data/" in relative
        if not path.is_file():
            (missing_data if is_data else errors).append(f"Missing: {relative}")
        elif sha256(path) != expected:
            errors.append(f"Hash mismatch: {relative}")
    contracts = []
    for sample in SAMPLES:
        folder = sample_dir(sample, root)
        try:
            task = strict_json(folder / "tests/task.json")
            config = tomllib.loads((folder / "task.toml").read_text())
            answer = task["metadata"]["harbor_answer_path"]
            if not isinstance(answer, str) or not re.fullmatch(
                r"/workspace/[A-Za-z0-9_][A-Za-z0-9_.-]*\.json", answer
            ):
                raise ValueError("Invalid published answer path")
            if answer not in config["artifacts"]:
                raise ValueError("Answer path is not a declared task artifact")
            contracts.append({"sample": sample, "answer_artifact": answer})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{sample}: {exc}")
    if require_data:
        errors.extend(missing_data)
    for relative in manifest["data_files"]:
        if not (root / relative).is_file() and f"Missing: {relative}" not in missing_data:
            missing_data.append(f"Missing: {relative}")
            if require_data:
                errors.append(f"Missing: {relative}")
    return {"source_revision": manifest["source_revision"],
            "source_verified": not errors, "data_present": not missing_data,
            "contracts": contracts, "errors": errors, "missing_data": missing_data,
            "scope": "source preflight; not dependency, scientific or sandbox validation"}


def load_verifier(sample: str, root: Path = ROOT):
    if importlib.metadata.version("latch-eval-tools") != "0.4.60":
        raise ValueError("Install the locked latch-eval-tools 0.4.60 verifier wheel")
    # Package initialization imports LiteLLM. Use its bundled price map so that
    # a host grader smoke test does not fetch remote pricing metadata on import.
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    path = sample_dir(sample, root) / "tests/run_grader.py"
    name = "public_sample_verifier_" + sample.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def grade(sample: str, answer: Path, output: Path, root: Path = ROOT) -> dict:
    """Run actual numeric, label, composite and veto checks; no fixture stubs."""
    report = preflight(root)
    if not report["source_verified"]:
        raise ValueError("Source preflight failed: " + "; ".join(report["errors"]))
    # Keep each result directory distinct so a failed run cannot reuse stale output.
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"Output directory must be empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    try:
        raw_answer = answer.read_bytes()
        value = strict_json(answer, raw_answer)
    except (OSError, ValueError) as exc:
        summary = {"sample": sample, "grading_status": "invalid_answer",
                   "task_success": False, "diagnostic_reward": None,
                   "error": str(exc), "scope": "host input validation"}
    else:
        folder = sample_dir(sample, root)
        task = strict_json(folder / "tests/task.json")
        verifier = load_verifier(sample, root)
        verifier.VERIFIER_DIR = output.resolve()
        with tempfile.TemporaryDirectory(prefix="proteomics-answer-") as temporary:
            work = Path(temporary)
            filename = Path(task["metadata"]["harbor_answer_path"]).name
            (work / filename).write_text(json.dumps(value, allow_nan=False))
            reward = verifier.grade_existing_eval(folder / "tests/task.json", work)
        result = strict_json(output / "grader_result.json")
        if type(result["passed"]) is not bool or not math.isfinite(reward):
            raise ValueError("Verifier returned an invalid pass/reward contract")
        summary = {"sample": sample, "grading_status": "graded",
                   "task_success": result["passed"], "diagnostic_reward": reward,
                   "answer_sha256": hashlib.sha256(raw_answer).hexdigest(),
                   "source_revision": report["source_revision"],
                   "python_version": sys.version.split()[0],
                   "verifier_version": importlib.metadata.version("latch-eval-tools"),
                   "scope": "unchanged host verifier; not a Harbor or official benchmark run"}
    (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("preflight")
    check.add_argument("--require-data", action="store_true")
    run = commands.add_parser("grade")
    run.add_argument("sample", choices=SAMPLES)
    run.add_argument("answer", type=Path)
    run.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "preflight":
            result = preflight(require_data=args.require_data)
            ok = result["source_verified"]
        else:
            result = grade(args.sample, args.answer, args.output)
            ok = result["grading_status"] == "graded"
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(2, f"Validation failed: {exc}\n")
    print(json.dumps(result, indent=2, allow_nan=False))
    # Exit 0 means grading completed, not that the scientific answer passed.
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
