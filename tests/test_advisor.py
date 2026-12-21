from __future__ import annotations

from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow import knowledge
from fpga_flow.advisor import _break_even, advise, review_timing, summarize, timing_summary
from fpga_flow.exploration import suggest
from fpga_flow.rtl_check import rtl_check


REPORT = """WNS(ns) TNS(ns) WHS(ns) THS(ns) WPWS(ns) TPWS(ns) TPWS Total Endpoints
-------- ----- ------- ---- --- ----
0.5 0 0 12 0.1 0 0 10 -0.1 -0.3 3 9
Slack (MET) : 0.5ns
  Source: inst/a
  Destination: inst/b
  Path Group: clk
  Path Type: Setup (Max)
  Data Path Delay: 2.1ns (logic 0.1ns (4.8%) route 2.0ns (95.2%))
  Logic Levels: 1 (LUT2=1)
"""


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        self.record = {"stage": "impl", "target": "board", "status": "succeeded",
                       "outputs": {}, "run_id": "run", "elapsed_seconds": 100}
        store = SimpleNamespace(run_path=lambda run: root / "run.json",
                                read_run_record=lambda run: self.record,
                                list_runs=lambda **kw: [self.record])
        self.engine = SimpleNamespace(profile=SimpleNamespace(root=root), store=store, plan=lambda **kw: {
            "target": "board", "status": "ready", "stages": [
                {"stage": "impl", "target": None, "action": "run", "detail": "changed"}]})

    def put(self, file, text, group="outputs"):
        path = self.root / file
        path.write_bytes(text.encode())
        self.record.setdefault(group, {})[file] = sha256(text.encode()).hexdigest()
        return path

    def test_authenticated_timing_is_not_signoff(self):
        self.assertEqual(review_timing(self.engine, "run")["status"], "failed")
        path = self.put("timing_summary.rpt", REPORT)
        self.put("cdc.rpt", "CDC-1 Critical 5 unknown\nSource Clock: a\nCDC-1 Critical 9 repeated\n")
        self.put("utilization.rpt", "| Block RAM Tile | 6.5 | 0 | 0 | 12 | 54.2 |\n")
        result = review_timing(self.engine, "run")
        self.assertEqual(result["status"], "report-only")
        self.assertEqual(result["violations"], [path.name])
        self.assertEqual(result["reports"][0]["critical_paths"]["setup"]["route_ns"], 2)
        self.assertEqual(result["auxiliary"][0]["summary"]["CDC-1"]["count"], 5)
        self.assertEqual(result["auxiliary"][1]["summary"]["Block RAM Tile"]["used"], 6.5)
        path.write_bytes((REPORT + "changed tail\n").encode())
        result = review_timing(self.engine, "run")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("wns_ns", result["reports"][0])

    def test_rejects_invalid_coverage(self):
        for row in ("0 0 0 0", "nan 0 0 2", "0 0 4 2", "0 0 2"):
            with self.assertRaises(ValueError):
                timing_summary(REPORT.replace("0.5 0 0 12", row).splitlines())

    def test_fallback_visible_even_on_success(self):
        path = self.put("stdout.log", """FPGA_FLOW_IMPL_BEGIN mode=incremental
place_design: Time (s): cpu = 00:02:00 ; elapsed = 00:01:00.50
| Type | Matched % (of Total) | Current Reuse % (of Total) | Fixed % (of Total) | Total |
| Cells | 99.9 | 97.42 | 0 | 2000 |
Effective congestion level: 4
--- Incremental implementation failed; retrying from a clean placement and routing run
FPGA_FLOW_IMPL_BEGIN mode=clean
""", "evidence")
        row = advise(self.engine, "impl", inspect_logs=True)["stages"][0]
        self.assertEqual(row["fallback_runs"], ["run"])
        self.assertFalse(row["implementation"]["automatic_retry"])
        impl = review_timing(self.engine, "run")["implementation"]
        self.assertEqual(impl["current_reuse_percent"], [{"Cells": 97.42}])
        self.assertEqual(impl["phase_observations"][0]["seconds"], 60.5)
        self.assertEqual(impl["peak_reported_congestion_level"], 4)
        path.write_text("FPGA_FLOW_IMPL_BEGIN mode=clean\n")
        self.assertEqual(advise(self.engine, "impl", inspect_logs=True)["stages"][0]["observed_modes"],
                         {"unknown": 1})

    def test_latency_excludes_hits_and_failures(self):
        stats = summarize([self.record, dict(self.record, elapsed_seconds=200),
                           dict(self.record, cache_hit=True, elapsed_seconds=2),
                           dict(self.record, status="failed", elapsed_seconds=500)])
        self.assertEqual(stats["successful_median_seconds"], 150)
        self.assertEqual(stats["successful_p90_seconds"], 200)
        self.assertEqual(stats["failed_seconds"], 500)
        self.assertEqual(stats["observed_seconds"], 800)
        self.assertIn("报告解析", knowledge.query("show", "BUILD-011")["item"]["boundary"])

    def test_cost_threshold_excludes_combined_runs(self):
        rows = {"clean": [self.record], "incremental_then_clean": [self.record],
                "incremental": [dict(self.record, elapsed_seconds=50)]}
        self.assertTrue(_break_even(rows)["status"].startswith("insufficient"))
        rows["incremental"].append(dict(self.record, status="failed", elapsed_seconds=75))
        self.assertAlmostEqual(_break_even(rows)["success_fraction_must_exceed"], 0.6)
        record = dict(self.record, fingerprint="same")
        stats = summarize([record, dict(record, run_id="rerun"), dict(record, cache_hit=True)])
        self.assertEqual(stats["repeated_attempts"], 1)
        self.assertEqual(stats["repeat_examples"], [["run", "rerun"]])

    def test_missing_tool_and_timeout_fail_closed(self):
        with tempfile.TemporaryDirectory(dir=".") as local:
            path = Path(local) / "source.sv"
            path.write_text("module ok; endmodule\n")
            with patch("shutil.which", return_value=None):
                self.assertEqual(rtl_check([path])["status"], "failed")
            import subprocess
            with patch("shutil.which", return_value="/fake"), patch("subprocess.run",
                        side_effect=subprocess.TimeoutExpired("slang", 30)):
                self.assertEqual(rtl_check([path])["checks"][0]["status"], "timeout")

    @unittest.skipUnless(shutil.which("slang") and shutil.which("ghdl"), "requires slang and GHDL")
    def test_real_syntax_rejects_bad_body(self):
        with tempfile.TemporaryDirectory(dir=".") as local:
            sv, vhd = Path(local) / "a.sv", Path(local) / "a.vhd"
            sv.write_text("module ok; endmodule\n")
            vhd.write_text("entity ok is end; architecture a of ok is begin end;\n")
            self.assertEqual(rtl_check([sv, vhd])["status"], "passed")
            sv.write_text("module bad; assign x = ; endmodule\n")
            vhd.write_text("entity bad is end; architecture a of bad is begin o <= ; end;\n")
            self.assertEqual([r["status"] for r in rtl_check([sv, vhd])["checks"]], ["failed", "failed"])


@unittest.skipUnless(find_spec("optuna"), "requires optimization extra")
class ExplorationTests(unittest.TestCase):
    def setUp(self):
        self.example = json.loads((Path(__file__).parents[1] / "examples/exploration.json").read_text())

    def test_budget_and_unseen_only(self):
        data = self.example
        for _ in range(3):
            result = suggest(data)
            self.assertEqual(result, suggest(data))
            self.assertFalse(result["commands_launched"])
            self.assertNotIn(result["trial"]["params"], [t["params"] for t in data["trials"]])
            data["trials"].append(result["trial"])
        self.assertEqual(suggest(data)["status"], "budget-exhausted")

    def test_pareto_excludes_violations_and_dominated_trials(self):
        data = self.example
        good, failed = data["trials"]
        data["space"]["depth"] = [32, 64]
        for depth, style, lut, hold in [(32, "block", 20, -0.01), (64, "distributed", 90, 0.3)]:
            data["trials"].append(dict(good, params={"depth": depth, "style": style},
                                       metrics=dict(good["metrics"], lut=lut, whs_ns=hold)))
        result = suggest(data)
        self.assertEqual(result["status"], "space-exhausted")
        self.assertEqual(result["accepted"], 2)
        self.assertEqual(result["pareto"], [good["params"]])

    def test_rejects_mixed_baselines_and_missing_coverage(self):
        good = self.example["trials"][0]
        for change in ({"design": "other"}, {"metrics": {}}, {"metrics": dict(good["metrics"], lut=True)}):
            with self.assertRaises(ValueError):
                suggest(dict(self.example, trials=[dict(good, **change)]))
