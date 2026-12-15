"""Real released graders: verify scientific answer contracts and failure reporting."""

import copy
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from sample_validation import grade, load_verifier, preflight, SAMPLES

ORACLES = {
    "eval-228964": {"n_decreased": 180, "log2_fold_change": -1.631},
    "eval-238356": {"pct_128C": 6.1, "pct_132C": 9.3, "pct_4IEA": 7.8,
                    "pct_DMSO": 5.2, "top_contaminant": "P00761"},
    "eval-243826": {"site_count": 1768, "GRMZM2G318780_P02": ["K537"],
                    "GRMZM2G067225_P01": ["K245", "K252", "K301", "K320"]},
}


class SampleContracts(unittest.TestCase):
    def test_provenance_hash_uses_the_graded_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            answer = folder / "answer.json"
            raw = json.dumps(ORACLES["eval-243826"]).encode()
            answer.write_bytes(raw)
            verifier = load_verifier("eval-243826")
            original_grade = verifier.grade_existing_eval
            def grade_then_change_original(*args):
                reward = original_grade(*args)
                answer.write_text('{}')
                return reward
            with patch("sample_validation.load_verifier", return_value=verifier), \
                 patch.object(verifier, "grade_existing_eval", side_effect=grade_then_change_original):
                result = grade("eval-243826", answer, folder / "result")
            self.assertTrue(result["task_success"])
            self.assertEqual(result["answer_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertNotEqual(result["answer_sha256"], hashlib.sha256(answer.read_bytes()).hexdigest())

    def test_loader_forces_the_bundled_cost_map(self):
        with patch.dict(os.environ, {"LITELLM_LOCAL_MODEL_COST_MAP": "False"}):
            load_verifier("eval-243826")
            self.assertEqual(os.environ["LITELLM_LOCAL_MODEL_COST_MAP"], "True")
    def run_answer(self, sample, answer):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            path = folder / "answer.json"
            path.write_text(json.dumps(answer))
            result = grade(sample, path, folder / "result")
            raw = json.loads((folder / "result/grader_result.json").read_text())
            self.assertEqual(result["task_success"], raw["passed"])
            self.assertTrue((folder / "result/eval_answer.json").is_file())
            return result

    def test_public_oracles_match_released_solution_fixtures(self):
        for sample in SAMPLES:
            with self.subTest(sample=sample):
                shell = (ROOT / "sample_evals" / sample / "solution/solve.sh").read_text()
                published = json.loads(shell.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0])
                self.assertEqual(ORACLES[sample], published)
                result = self.run_answer(sample, ORACLES[sample])
                self.assertTrue(result["task_success"])
                self.assertEqual(result["diagnostic_reward"], 1)

    def test_wrong_maize_count_keeps_partial_credit_but_fails(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["site_count"] = 1876
        result = self.run_answer("eval-243826", value)
        self.assertFalse(result["task_success"])
        self.assertAlmostEqual(result["diagnostic_reward"], 2 / 3)

    def test_maize_k126_veto_removes_all_credit(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["GRMZM2G067225_P01"].append("K126")
        result = self.run_answer("eval-243826", value)
        self.assertFalse(result["task_success"])
        self.assertEqual(result["diagnostic_reward"], 0)

    def test_allowed_maize_relocation_preserved(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["site_count"] = 1788
        value["GRMZM2G067225_P01"].append("K124")
        self.assertTrue(self.run_answer("eval-243826", value)["task_success"])

    def test_open_count_range_boundaries(self):
        for count in (1730, 1800):
            with self.subTest(count=count):
                value = copy.deepcopy(ORACLES["eval-243826"])
                value["site_count"] = count
                self.assertFalse(self.run_answer("eval-243826", value)["task_success"])

    def test_worm_depth_trap_fails(self):
        result = self.run_answer("eval-228964", {"n_decreased": 641, "log2_fold_change": -2.182})
        self.assertFalse(result["task_success"])

    def test_contaminant_wrong_accession_fails_but_retains_partial_reward(self):
        value = dict(ORACLES["eval-238356"], top_contaminant="Q5XQN5")
        result = self.run_answer("eval-238356", value)
        self.assertFalse(result["task_success"])
        self.assertAlmostEqual(result["diagnostic_reward"], 0.8)

    def test_contaminant_accession_prefix_is_accepted(self):
        value = dict(ORACLES["eval-238356"], top_contaminant="CON__P00761")
        self.assertTrue(self.run_answer("eval-238356", value)["task_success"])

    def test_missing_fields_do_not_pass(self):
        for sample in SAMPLES:
            with self.subTest(sample=sample):
                self.assertFalse(self.run_answer(sample, {})["task_success"])

    def test_empty_maize_sets_fail(self):
        value = {"site_count": 1768, "GRMZM2G318780_P02": [], "GRMZM2G067225_P01": []}
        self.assertFalse(self.run_answer("eval-243826", value)["task_success"])

    def test_set_order_and_duplicates_preserve_grader_behavior(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["GRMZM2G067225_P01"].reverse()
        value["GRMZM2G067225_P01"].append("K245")
        self.assertTrue(self.run_answer("eval-243826", value)["task_success"])

    def test_malformed_missing_and_nonfinite_answers_are_explicit(self):
        invalid = ('{', '[]', '{"site_count": NaN}', '{"site_count": 1e999}',
                   '{"site_count": 1768, "site_count": 1876}', None)
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            for index, text in enumerate(invalid):
                with self.subTest(text=text):
                    answer = folder / f"answer{index}.json"
                    if text is not None:
                        answer.write_text(text)
                    output = folder / f"result{index}"
                    result = grade("eval-243826", answer, output)
                    self.assertEqual(result["grading_status"], "invalid_answer")
                    self.assertFalse(result["task_success"])
                    self.assertIsNone(result["diagnostic_reward"])
                    self.assertFalse((output / "grader_result.json").exists())

    def test_preflight_detects_modified_source_and_missing_data(self):
        self.assertTrue(preflight()["source_verified"])
        with tempfile.TemporaryDirectory() as temporary:
            import shutil
            root = Path(temporary)
            for sample in SAMPLES:
                shutil.copytree(ROOT / "sample_evals" / sample, root / "sample_evals" / sample,
                                ignore=shutil.ignore_patterns("task_data"))
            self.assertTrue(preflight(root)["source_verified"])
            data_check = preflight(root, require_data=True)
            self.assertFalse(data_check["data_present"])
            self.assertFalse(data_check["source_verified"])
            self.assertTrue(any("/task_data/" in item for item in data_check["errors"]))
            changed = root / "sample_evals/eval-243826/tests/run_grader.py"
            changed.write_text(changed.read_text() + "\n# changed\n")
            report = preflight(root, require_data=True)
            self.assertFalse(report["source_verified"])
            self.assertTrue(any("Hash mismatch" in item for item in report["errors"]))

    def test_existing_output_cannot_supply_stale_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / "grader_result.json").write_text('{"passed": true}')
            with self.assertRaisesRegex(ValueError, "must be empty"):
                grade("eval-243826", output / "missing.json", output)

    def test_cli_exit_means_grading_completed_not_answer_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            answer = folder / "answer.json"
            answer.write_text('{}')
            completed = subprocess.run([sys.executable, str(ROOT / "scripts/sample_validation.py"),
                "grade", "eval-243826", str(answer), "--output", str(folder / "result")],
                text=True, capture_output=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertFalse(json.loads(completed.stdout)["task_success"])


if __name__ == "__main__":
    unittest.main()
