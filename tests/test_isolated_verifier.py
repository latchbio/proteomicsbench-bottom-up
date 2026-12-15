"""Unit guards and opt-in real offline-container contract checks."""

import copy
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from isolated_verifier import cleanup_container, container_exists, container_user, run, verify_vendor
from test_sample_validation import ORACLES


class RuntimeGuards(unittest.TestCase):
    def test_started_container_is_removed_and_absence_confirmed(self):
        with patch("isolated_verifier.docker") as command:
            command.return_value.stdout = ""
            cleanup_container("proteomics-verifier-owned", created=True)
            self.assertEqual(command.call_args_list[0].args[0], ["rm", "-f", "proteomics-verifier-owned"])
            self.assertEqual(command.call_args_list[0].kwargs["timeout"], 30)
            self.assertEqual(command.call_args_list[1].kwargs["timeout"], 10)

    def test_uncertain_create_checks_exact_name_then_removes_it(self):
        from unittest.mock import Mock
        with patch("isolated_verifier.docker", side_effect=[Mock(stdout="owned-id\n"), Mock(stdout=""), Mock(stdout="")]) as command:
            cleanup_container("proteomics-verifier-owned", created=False)
            self.assertIn("name=^/proteomics-verifier-owned$", command.call_args_list[0].args[0])
            self.assertEqual(command.call_args_list[1].args[0], ["rm", "-f", "proteomics-verifier-owned"])

    def test_unavailable_daemon_does_not_claim_cleanup(self):
        with patch("isolated_verifier.docker", side_effect=subprocess.TimeoutExpired("docker", 10)):
            with self.assertRaisesRegex(RuntimeError, "Could not confirm container cleanup"):
                cleanup_container("proteomics-verifier-owned", created=False)

    def test_successful_empty_listing_does_not_remove_other_containers(self):
        with patch("isolated_verifier.docker") as command:
            command.return_value.stdout = ""
            cleanup_container("proteomics-verifier-owned", created=False)
            self.assertEqual(command.call_count, 1)

    def test_failed_removal_does_not_claim_cleanup(self):
        with patch("isolated_verifier.docker", side_effect=subprocess.CalledProcessError(1, "docker")):
            with self.assertRaisesRegex(RuntimeError, "Could not confirm container cleanup"):
                cleanup_container("proteomics-verifier-owned", created=True)
    def test_rootless_user_maps_to_daemon_owner(self):
        self.assertEqual(container_user(["name=rootless", "name=seccomp"], 1001, 1002), "0:0")
        self.assertEqual(container_user(["name=seccomp"], 1001, 1002), "1001:1002")

    def test_mounted_vendor_must_match_original_wheel(self):
        wheel = ROOT / "sample_evals/eval-243826/tests/wheels/latch_eval_tools-0.4.60-py3-none-any.whl"
        with tempfile.TemporaryDirectory() as temporary:
            vendor = Path(temporary)
            with zipfile.ZipFile(wheel) as archive:
                files = [name for name in archive.namelist()
                         if name.startswith("latch_eval_tools/") and name.endswith(".py")]
                for name in files:
                    destination = vendor / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(archive.read(name))
            self.assertEqual(verify_vendor(vendor, wheel), len(files))
            (vendor / files[0]).write_text("# modified verifier\n")
            with self.assertRaisesRegex(ValueError, "differs"):
                verify_vendor(vendor, wheel)

    def test_unpinned_image_is_rejected_before_docker(self):
        with patch("isolated_verifier.sys.platform", "linux"), \
             patch("isolated_verifier.docker") as command:
            with self.assertRaisesRegex(ValueError, "immutable image"):
                run("eval-243826", Path("missing"), Path("output"), Path("vendor"), image="python:latest")
            command.assert_not_called()


@unittest.skipUnless(os.environ.get("PROTEOMICS_RUN_DOCKER_TESTS") == "1", "Opt-in Linux Docker tests")
class IsolatedContracts(unittest.TestCase):
    def check_answer(self, sample, value):
        vendor = Path(os.environ["PROTEOMICS_VENDOR_SITE_PACKAGES"])
        with tempfile.TemporaryDirectory(prefix="proteomics-container-test-",
                dir=os.environ.get("PROTEOMICS_DOCKER_TEST_DIR")) as temporary:
            folder = Path(temporary)
            answer = folder / "answer.json"
            answer.write_text(json.dumps(value) if not isinstance(value, str) else value)
            result = run(sample, answer, folder / "output", vendor)
            probe = json.loads((folder / "output/logs/runtime-probe.json").read_text())
            self.assertEqual(probe["network_interfaces"], ["lo"])
            self.assertEqual(probe["effective_capabilities"], "0000000000000000")
            self.assertEqual(probe["no_new_privileges"], "1")
            return result

    def test_original_oracles(self):
        for sample, value in ORACLES.items():
            with self.subTest(sample=sample):
                result = self.check_answer(sample, value)
                self.assertTrue(result["task_success"])
                self.assertEqual(result["diagnostic_reward"], 1)

    def test_wrong_count_retains_reward_without_success(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["site_count"] = 1876
        result = self.check_answer("eval-243826", value)
        self.assertFalse(result["task_success"])
        self.assertAlmostEqual(result["diagnostic_reward"], 2 / 3)

    def test_veto_removes_all_credit(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["GRMZM2G067225_P01"].append("K126")
        result = self.check_answer("eval-243826", value)
        self.assertFalse(result["task_success"])
        self.assertEqual(result["diagnostic_reward"], 0)

    def test_valid_alternative_still_passes(self):
        value = copy.deepcopy(ORACLES["eval-243826"])
        value["site_count"] = 1788
        value["GRMZM2G067225_P01"].append("K124")
        self.assertTrue(self.check_answer("eval-243826", value)["task_success"])

    def test_malformed_json_is_an_execution_error(self):
        result = self.check_answer("eval-243826", "{")
        self.assertEqual(result["grading_status"], "execution_error")
        self.assertFalse(result["task_success"])
        self.assertIsNone(result["diagnostic_reward"])


if __name__ == "__main__":
    unittest.main()
