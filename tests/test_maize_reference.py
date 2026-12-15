import os
import csv
import io
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from maize_reference import analyze, classify, gg_positions


def site(sequence, gg_index, identifiers="1", protein_terminal=False):
    start = 15 - gg_index
    window = list("A" * 31)
    for offset, amino in enumerate(sequence):
        window[start + offset] = amino
    if protein_terminal:
        window[16:] = "_" * 15
    return {"Sequence window": "".join(window), "Evidence IDs": identifiers}


class EvidenceChecks(unittest.TestCase):
    def write_archive(self, path, evidence_rows):
        first = {**site("AKA", 1), "id": "1", "Protein": "GRMZM2G318780_P02", "Position": "12",
                 "Reverse": "", "Potential contaminant": "", "Localization prob": "0.75"}
        rows = [first, dict(first, id="2", Reverse="+", **{"Evidence IDs": "999"}),
                dict(first, id="3", **{"Potential contaminant": "+", "Evidence IDs": "998"}),
                dict(first, id="4", **{"Localization prob": "0.74", "Evidence IDs": "997"})]
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in (("GlyGly (K)Sites.txt", rows), ("evidence.txt", evidence_rows)):
                stream = io.StringIO()
                fields = list(content[0]) if content else ["id", "Sequence", "Modified sequence"]
                writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
                writer.writeheader()
                writer.writerows(content)
                archive.writestr(name, stream.getvalue())

    def test_filtered_archive_yields_answer_and_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.zip"
            self.write_archive(path, [{"id": "1", "Sequence": "AKA", "Modified sequence": "_AK(gl)A_"}])
            output = Path(temporary) / "result"
            result = analyze(path, output)
            self.assertEqual(result["answer"]["site_count"], 1)
            self.assertEqual(result["answer"]["GRMZM2G318780_P02"], ["K12"])
            self.assertEqual(result["report"]["table_rows"], 4)
            self.assertEqual(result["report"]["confident_nondecoy_noncontaminant_rows"], 1)
            self.assertTrue((output / "site_evidence.csv").is_file())

    def test_missing_or_duplicate_referenced_evidence_stops_analysis(self):
        row = {"id": "1", "Sequence": "AKA", "Modified sequence": "_AK(gl)A_"}
        for evidence in ([], [row, row]):
            with self.subTest(evidence=evidence), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "input.zip"
                self.write_archive(path, evidence)
                output = Path(temporary) / "result"
                with self.assertRaisesRegex(ValueError, "Missing|Duplicate"):
                    analyze(path, output)
                self.assertFalse(output.exists())
    @unittest.skipUnless(os.environ.get("PROTEOMICS_MAIZE_ARCHIVE"), "Set PROTEOMICS_MAIZE_ARCHIVE for real-data check")
    def test_published_archive_reference_counts(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = analyze(Path(os.environ["PROTEOMICS_MAIZE_ARCHIVE"]), Path(temporary) / "result")
            self.assertEqual(result["answer"], {"site_count": 1768,
                "GRMZM2G318780_P02": ["K537"], "GRMZM2G067225_P01": ["K245", "K252", "K301", "K320"]})
            self.assertEqual(result["report"]["dropped_terminal_only_rows"], 108)
            self.assertEqual(result["report"]["kept_protein_terminal_rows"], 3)
            self.assertEqual(result["report"]["kept_mixed_evidence_rows"], 35)
            self.assertEqual(result["report"]["input_sha256"], "51e7e5e3bba1ea2846f6bf284538ec658b2f343b5902efd9441c92e3f1afd84e")
    def test_peptide_terminal_only_is_removed(self):
        row = site("AK", 1)
        self.assertTrue(classify(row, {1: {"Sequence": "AK", "Modified sequence": "_AK(gl)_"}})["drop"])

    def test_protein_terminal_exception_stays(self):
        row = site("AK", 1, protein_terminal=True)
        self.assertFalse(classify(row, {1: {"Sequence": "AK", "Modified sequence": "_AK(gl)_"}})["drop"])

    def test_mixed_evidence_stays(self):
        row = site("AKAK", 1, "1;2")
        evidence = {1: {"Sequence": "AK", "Modified sequence": "_AK(gl)_"},
                    2: {"Sequence": "AKAK", "Modified sequence": "_AK(gl)AK_"}}
        result = classify(row, evidence)
        self.assertFalse(result["drop"])
        self.assertEqual(result["internal_gg_evidence"], 1)
        self.assertEqual(result["terminal_gg_evidence"], 1)

    def test_modifications_keep_residue_coordinates(self):
        self.assertEqual(gg_positions("_AM(ox)K(gl)Q(de)K_", "AMKQK"), [2])

    def test_bad_modification_sequence_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "reconstruct"):
            gg_positions("_AK(gl)_", "AA")

    def test_unconsumed_or_unbalanced_modification_text_is_rejected(self):
        for modified in ("_AK(gl", "_AK(gl)garbage_", "_AK)_", "_AK((gl)_", "_AK()_"):
            with self.subTest(modified=modified), self.assertRaisesRegex(ValueError, "Malformed"):
                gg_positions(modified, "AK")

    def test_unmatched_evidence_is_flagged(self):
        result = classify(site("AK", 1), {1: {"Sequence": "CK", "Modified sequence": "_CK(gl)_"}})
        self.assertFalse(result["drop"])
        self.assertEqual(result["matched_evidence"], 0)
        self.assertEqual(result["unmatched_evidence"], 1)

    def test_archive_missing_columns_fails_without_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("GlyGly (K)Sites.txt", "id\n1\n")
            output = Path(temporary) / "result"
            with self.assertRaisesRegex(ValueError, "missing columns"):
                analyze(path, output)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
