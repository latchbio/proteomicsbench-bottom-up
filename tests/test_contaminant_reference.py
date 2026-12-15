import copy
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from contaminant_reference import analyze, CONDITIONS, FEATURE


def row(identifier, sequence, protein, contaminant, score, pep, intensity):
    return {"id": identifier, "Sequence": sequence, "Proteins": protein,
        "Potential contaminant": "+" if contaminant else "", "Reverse": "", "Score": score,
        "PEP": pep, "Intensity": intensity * 12,
        **{f"Intensity {condition}{index}": intensity for condition in CONDITIONS for index in (1, 2, 3)}}


class ContaminantReference(unittest.TestCase):
    def setUp(self):
        self.rows = [row("1", "TARGET", "TARGET", False, 80, .001, 100),
                     row("2", "TRYPSIN", "CON__P00761", True, 80, .001, 10),
                     row("3", FEATURE, "CON__KERATIN", True, 25.9, .0028, 20),
                     row("4", "RANDOM", "CON__RANDOM", True, 0, .2, 50)]

    def execute(self, rows, duplicate_header=None):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            table = folder / "input.txt"
            with table.open("w", newline="") as stream:
                fields = list(rows[0]) + ([duplicate_header] if duplicate_header else [])
                writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
                writer.writeheader(); writer.writerows(rows)
            result = analyze(table, folder / "result")
            self.assertEqual(result["report"]["input_sha256"], hashlib.sha256(table.read_bytes()).hexdigest())
            self.assertTrue((folder / "result/peptide_evidence.csv").is_file())
            return result

    def test_four_routes_and_unfiltered_trap(self):
        result = self.execute(self.rows)
        variants = result["report"]["variants"]
        self.assertAlmostEqual(variants["score_drop"]["128C"], 100 * 10 / 110)
        self.assertAlmostEqual(variants["score_move"]["128C"], 100 * 10 / 130)
        self.assertEqual(variants["score_drop"], variants["pep_drop"])
        self.assertGreater(result["report"]["unfiltered_baseline"]["128C"], variants["score_drop"]["128C"])
        self.assertGreater(result["report"]["pep_feature_kept_baseline"]["128C"], variants["pep_drop"]["128C"])
        self.assertEqual(result["answer"]["top_contaminant"], "P00761")

    def test_large_unused_evidence_field_is_supported(self):
        rows = [dict(item, **{"MS/MS IDs": "1;" * 80000}) for item in self.rows]
        self.assertEqual(self.execute(rows)["answer"], self.execute(self.rows)["answer"])

    def test_duplicate_and_missing_feature_fail(self):
        for rows in (self.rows + [dict(self.rows[2], id="5")], [r for r in self.rows if r["Sequence"] != FEATURE]):
            with self.subTest(rows=len(rows)), self.assertRaisesRegex(ValueError, "challenged MS1 feature"):
                self.execute(rows)

    def test_duplicate_ids_and_invalid_values_fail(self):
        for key, value in (("id", "1"), ("Intensity 128C1", -1), ("Intensity 128C1", float('inf')),
                           ("Potential contaminant", "unknown"), ("Reverse", "+")):
            with self.subTest(key=key):
                rows = copy.deepcopy(self.rows);rows[1][key] = value
                with self.assertRaises(ValueError):self.execute(rows)

    def test_duplicate_intensity_header_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate peptide-table columns"):
            self.execute(self.rows, duplicate_header="Intensity 128C1")

    def test_out_of_range_deposited_pep_is_reported_not_clamped(self):
        rows = copy.deepcopy(self.rows);rows[3]["PEP"] = 1.1
        result = self.execute(rows)
        self.assertEqual(result["report"]["pep_above_one_rows"], 1)
        self.assertEqual(result["answer"], self.execute(self.rows)["answer"])

    def test_missing_run_and_zero_signal_fail(self):
        rows = copy.deepcopy(self.rows)
        for item in rows: del item["Intensity DMSO3"]
        with self.assertRaisesRegex(ValueError, "Missing columns"):self.execute(rows)
        rows = copy.deepcopy(self.rows)
        for item in rows:
            for index in (1, 2, 3):item[f"Intensity DMSO{index}"] = 0
        with self.assertRaisesRegex(ValueError, "No quantified signal"):self.execute(rows)

    @unittest.skipUnless(os.environ.get("PROTEOMICS_CONTAMINANT_TABLE"), "Set table for real-data check")
    def test_published_table_matches_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = analyze(Path(os.environ["PROTEOMICS_CONTAMINANT_TABLE"]), Path(temporary) / "result")
            self.assertEqual(result["answer"], {"pct_128C": 6.1, "pct_132C": 9.3, "pct_4IEA": 7.8,
                                              "pct_DMSO": 5.2, "top_contaminant": "P00761"})
            self.assertEqual(result["report"]["peptide_rows"], 5512)

    @unittest.skipUnless(os.environ.get("PROTEOMICS_CONTAMINANT_TABLE") and
                         os.environ.get("PROTEOMICS_RUN_DOCKER_TESTS") == "1", "Opt-in generated-answer verifier check")
    def test_generated_answer_passes_host_and_isolated_verifiers(self):
        from sample_validation import grade
        from isolated_verifier import run
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROTEOMICS_DOCKER_TEST_DIR")) as temporary:
            folder = Path(temporary)
            analyze(Path(os.environ["PROTEOMICS_CONTAMINANT_TABLE"]), folder/"analysis")
            answer = folder/"analysis/analysis_output.json"
            self.assertTrue(grade("eval-238356", answer, folder/"host")["task_success"])
            self.assertTrue(run("eval-238356", answer, folder/"isolated",
                Path(os.environ["PROTEOMICS_VENDOR_SITE_PACKAGES"]))["task_success"])


if __name__ == "__main__": unittest.main()
