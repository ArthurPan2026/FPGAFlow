import json
import unittest
from unittest.mock import patch

from fpga_flow.ip_replay import _clock_selection, _crossings, _nested_tool, replay


class ReplayTests(unittest.TestCase):
    def test_scope_and_counterexamples(self):
        result = replay()
        self.assertEqual("pass", result["status"])
        self.assertEqual("synthetic_python_models_only", result["scope"])
        self.assertFalse(result["product_evidence"])
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        self.assertEqual(result, replay())
        vectors = {}
        for case in result["cases"]:
            self.assertNotIn("source", case)
            self.assertEqual("pass", case["status"])
            self.assertEqual(["accept", "reject", "not_applicable"],
                             [v["observed"] for v in case["vectors"]])
            self.assertTrue(all(v["matched"] for v in case["vectors"]))
            vectors[case["id"]] = [v["evidence"] for v in case["vectors"]]
        self.assertEqual(["alternate", 10], vectors["CLOCK-002"][1]["selected"][1])
        self.assertEqual(["host", "local"], vectors["BUILD-010"][1]["resolved"])
        self.assertEqual(2, len(vectors["CDC-004"][1]["observed"]))
        self.assertEqual(0, vectors["RESET-002"][1]["effective_level"])
        self.assertEqual([False, False, True], vectors["AXIS-001"][0]["frame_errors"])
        self.assertEqual([True, False, True], vectors["AXIS-001"][1]["frame_errors"])
        self.assertEqual([2], vectors["TXN-002"][0]["pending"])
        self.assertEqual([], vectors["TXN-002"][1]["pending"])
        self.assertEqual([5, 4], [v["separation"] for v in vectors["MODEL-001"][:2]])
        self.assertTrue(vectors["FORMAL-001"][0]["mutant_counterexamples"])
        self.assertFalse(vectors["FORMAL-001"][1]["mutant_counterexamples"])
        self.assertEqual(0, vectors["MEAS-002"][1]["reported_delta"])
        self.assertEqual("baseline_cell", vectors["PPA-002"][1]["found"])
        self.assertNotEqual(vectors["RELEASE-001"][1]["planned_sha256"], vectors["RELEASE-001"][1]["observed_sha256"])

    def test_stage_identity_and_endpoint_mutations(self):
        roots = [["one", 8], ["two", 12]]
        for stages in ([[roots, 1, 0]], [[roots, 1, 0], [roots, 1, 1]],
                       [[roots, 1, 0], [[["one", 8], ["two", 16]], 1, 0]]):
            self.assertEqual("reject", _clock_selection(expected=roots[1], stages=stages)[0])
        path = ["a", "b", "source", "stage_zero", 3, "max_delay"]
        for index, value in enumerate(["b", "a", "other", "stage_one", 2, "false_path"]):
            wrong = path.copy()
            wrong[index] = value
            self.assertEqual("reject", _crossings(required=[path], observed=[wrong])[0])
        self.assertEqual("reject", _nested_tool(expected_child=["wrapper", "local"],
                                                actual_child=["wrapper", "shadow"])[0])

    def test_regressed_checker_blocks_replay(self):
        for broken in (
            {"status": "pass", "findings": []},
            {"status": "blocked", "findings": [{"severity": "error", "code": "unrelated"}]},
        ):
            with patch("fpga_flow.ip_replay.review", return_value=broken):
                result = replay()
            self.assertEqual("blocked", result["status"])
            self.assertEqual(["RESET-002", "TXN-002", "MEAS-002"], [c["id"] for c in result["cases"] if c["status"] == "blocked"])
