import csv
import hashlib
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from worm_reference import analyze, adjust_bh, ANIMALS, CONTROL, HEATSHOCK, validate_design


def protein(identifier, control, heatshock, fasta="sp|GENE|GENE_CAEEL", contaminant=""):
    return {"Protein IDs": identifier, "Fasta headers": fasta, "Reverse": "", "Contaminant": contaminant,
            **dict(zip(["Intensity " + animal for animal in ANIMALS], control + heatshock))}


class WormReference(unittest.TestCase):
    def setUp(self):
        self.rows = [protein("Q19680", [10+i for i in range(1,11)], [4+i for i in range(1,11)]),
            protein("UP", [50-i for i in range(1,11)], [80+i for i in range(1,11)]),
            protein("OTHER", [100+2*i for i in range(1,11)], [110+3*i for i in range(1,11)]),
            protein("SPARSE", [10]*4+[0]*6, [10]*4+[0]*6),
            protein("ECOLI", [1e9]*10, [1e9]*10, fasta="sp|GENE|GENE_ECOLI")]
        self.design = [{"Name": animal, "Fraction": 1, "Experiment": animal} for animal in ANIMALS]

    def execute(self, rows=None, design=None, duplicate_header=None, duplicate_design_header=None):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            for name, records in (("table.txt", rows or self.rows), ("design.txt", design or self.design)):
                with (folder/name).open("w", newline="") as stream:
                    fields = list(records[0]) + ([duplicate_header] if duplicate_header and name == "table.txt" else [])
                    if duplicate_design_header and name == "design.txt":fields.append(duplicate_design_header)
                    writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
                    writer.writeheader();writer.writerows(records)
            result = analyze(folder/"table.txt", folder/"design.txt", folder/"result")
            self.assertEqual(result["report"]["input_sha256"], hashlib.sha256((folder/"table.txt").read_bytes()).hexdigest())
            self.assertTrue((folder/"result/animal_evidence.csv").is_file())
            return result

    def test_total_signal_filtering_and_mutable_array_regression(self):
        result = self.execute()
        self.assertEqual(result["report"]["worm_groups"], 4)
        self.assertEqual(result["report"]["tested_groups"], 3)
        self.assertEqual(result["report"]["layout"]["biological_replicates_per_group"], 10)
        control, hs = [], []
        for group, destination in ((CONTROL, control), (HEATSHOCK, hs)):
            for animal in group:
                column="Intensity "+animal
                total=sum(item[column] for item in self.rows[:4])
                destination.append(math.log2(self.rows[0][column]/total))
        expected=sum(hs)/10-sum(control)/10
        self.assertAlmostEqual(result["answer"]["log2_fold_change"], expected, places=12)

    def test_injections_do_not_add_biological_replicates(self):
        design=self.design+[dict(self.design[0], Name="second-injection", Fraction=2)]
        result=self.execute(design=design)
        self.assertEqual(result["report"]["layout"]["biological_replicates_per_group"],10)
        self.assertEqual(result["report"]["layout"]["injections_per_animal"]["W1_Con"],2)

    def test_bh_matches_known_adjustments_and_rejects_nan(self):
        np.testing.assert_allclose(adjust_bh(np.array([.001,.01,.03,.2])), [.004,.02,.04,.2])
        with self.assertRaisesRegex(ValueError,"Non-finite"):adjust_bh(np.array([.1,np.nan]))

    def test_duplicate_intensity_header_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate protein-table columns"):
            self.execute(duplicate_header="Intensity W1_Con")

    def test_duplicate_design_header_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate design-table columns"):
            self.execute(duplicate_design_header="Experiment")

    def test_invalid_design_fails(self):
        for design in (self.design[:-1], self.design+[self.design[0]],
                       [dict(item,Fraction=0) for item in self.design]):
            with self.subTest(size=len(design)),self.assertRaises(ValueError):self.execute(design=design)

    def test_missing_target_invalid_intensity_and_flag_fail(self):
        cases=[]
        cases.append([item for item in self.rows if item["Protein IDs"]!="Q19680"])
        cases.append([dict(item,**{"Intensity W1_Con":-1}) for item in self.rows])
        cases.append([dict(item,Contaminant="unknown") for item in self.rows])
        for rows in cases:
            with self.subTest(rows=len(rows)),self.assertRaises(ValueError):self.execute(rows=rows)

    @unittest.skipUnless(os.environ.get("PROTEOMICS_WORM_TABLE") and os.environ.get("PROTEOMICS_WORM_DESIGN"), "Set worm inputs for real-data check")
    def test_published_table_matches_authored_analysis(self):
        with tempfile.TemporaryDirectory() as temporary:
            result=analyze(Path(os.environ["PROTEOMICS_WORM_TABLE"]),Path(os.environ["PROTEOMICS_WORM_DESIGN"]),Path(temporary)/"result")
            self.assertEqual(result["answer"]["n_decreased"],180)
            self.assertAlmostEqual(result["answer"]["log2_fold_change"],-1.631,places=3)
            self.assertEqual(result["report"]["tested_groups"],2024)
            self.assertEqual(result["report"]["increased_groups"],101)

    @unittest.skipUnless(os.environ.get("PROTEOMICS_WORM_TABLE") and os.environ.get("PROTEOMICS_WORM_DESIGN") and
                         os.environ.get("PROTEOMICS_RUN_DOCKER_TESTS") == "1", "Opt-in generated-answer verifier check")
    def test_generated_answer_passes_host_and_isolated_verifiers(self):
        from sample_validation import grade
        from isolated_verifier import run
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROTEOMICS_DOCKER_TEST_DIR")) as temporary:
            folder=Path(temporary)
            analyze(Path(os.environ["PROTEOMICS_WORM_TABLE"]),Path(os.environ["PROTEOMICS_WORM_DESIGN"]),folder/"analysis")
            answer=folder/"analysis/analysis_output.json"
            self.assertTrue(grade("eval-228964",answer,folder/"host")["task_success"])
            self.assertTrue(run("eval-228964",answer,folder/"isolated",
                Path(os.environ["PROTEOMICS_VENDOR_SITE_PACKAGES"]))["task_success"])


if __name__ == "__main__":unittest.main()
