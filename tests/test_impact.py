from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow import knowledge
from fpga_flow.engine import FlowEngine
from fpga_flow.fingerprint import sha256_file
from fpga_flow.hdl_impact import trace_sources, timing_links
from fpga_flow.impact import analyze_impact, _scope
from fpga_flow.intake import project_manifest_template
from fpga_flow.iteration import IterationError, _git_changes, plan_iteration, execute_iteration_plan


class ImpactTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name) / "demo"
        (root / "src").mkdir(parents=True)
        (root / "src/core.sv").write_text("module core; endmodule\n")
        (root / "src/clock.xdc").write_text("# clocks\n")
        (root / "src/run.tcl").write_text("# build\n")
        (root / "check.py").write_text("# standalone\n")
        env = patch.dict(os.environ, {"FPGA_FLOW_STATE_ROOT": str(root.parent / "state"),
                                      "XDG_STATE_HOME": str(root.parent / "empty")})
        env.start()
        self.addCleanup(env.stop)
        manifest = project_manifest_template({"project_root": str(root), "summary": {}}, project_id="impact")
        stages = []
        for name, deps in [("hw", []), ("bsp", ["hw"]), ("app", ["bsp"]), ("lint", [])]:
            code = ("import os;from pathlib import Path;"
                    f"p=Path(os.environ['FPGA_FLOW_OUTPUT_DIR'])/'{name}.txt';"
                    "p.parent.mkdir(parents=True,exist_ok=True);p.write_text('ok')")
            inputs = {"hw": ["src/**"], "lint": ["check.py"]}.get(name, [])
            stages.append(f"[workflow.stages.{name}]\n"
                          f'kind = "{"test" if name == "lint" else "build"}"\n'
                          f"needs = {json.dumps(deps)}\ninputs = {json.dumps(inputs)}\n"
                          f'outputs = ["build/fpga-flow/{name}.txt"]\n'
                          f"command = {json.dumps([sys.executable, '-c', code])}\n")
        manifest = manifest.replace("[workflow.stages]\n", "\n".join(stages) + "\n")
        manifest = manifest.replace("[workflow.suites]\n", '[workflow.suites]\nshort = ["lint"]\n')
        manifest = manifest.replace("[iteration.rules]\n",
                                    '[iteration.rules.logic]\npaths = ["src/**"]\n'
                                    'stages = ["hw", "bsp", "app"]\nsuites = ["short"]\n')
        self.config = root / "fpga-project.toml"
        self.config.write_text(manifest)
        self.engine = FlowEngine.from_file(self.config)
        from fpga_flow.iteration import _review_inputs
        declarations = _review_inputs(self.engine.profile, self.engine.profile.stages)
        self.policy = {"version": 1, "stages": {
            k: {"contract": v["contract"], "action":"host" if k=="lint" else "software", "reserve_mib":128}
            for k,v in declarations.items()}}
        (self.root/"verification.json").write_text(json.dumps(self.policy))

    def test_scope_without_baseline_does_not_launch_or_grant_reuse(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            r = analyze_impact(self.engine, "hw", changed_paths=["src/core.sv"], timing=True)
        self.assertIn("no-successful-baseline", r["issues"])
        self.assertIsNone(r["layers"]["rtl"]["changed"])
        self.assertFalse(r["reuse_authorized"])
        self.assertEqual(r["scope"]["downstream_stages"], ["app", "bsp"])
        self.assertFalse(self.engine.store.runs_dir.exists())

    def test_measured_delta_separate_from_focus_and_cache(self):
        self.engine.build("hw")
        producer = self.engine.store.latest_stage("hw")["run_id"]
        self.engine.build("hw")
        self.assertEqual(analyze_impact(self.engine, "hw")["baseline_run"], producer)
        (self.root / "src/run.tcl").write_text("# new report\n")
        r = analyze_impact(self.engine, "hw", changed_paths=["src/core.sv"])
        self.assertEqual(r["stage_cache"]["action"], "miss")
        self.assertEqual(r["focus_paths"], ["src/core.sv"])
        self.assertEqual(r["input_changes"], [
            {"path": "src/run.tcl", "layer": "scripts", "change": "modified"}])
        self.assertFalse(r["layers"]["rtl"]["changed"])
        self.assertFalse(r["layers"]["constraints"]["changed"])
        self.assertEqual(r["contract_changes"], [])
        self.assertEqual(r["scope"]["rule_suites"], ["short"])

    def test_removed_added_and_constraint_change(self):
        self.engine.build("hw")
        (self.root / "src/core.sv").rename(self.root / "src/new.sv")
        (self.root / "src/clock.xdc").write_text("# changed\n")
        r = analyze_impact(self.engine, "hw")
        self.assertIn("historical-rtl-references-unavailable", r["issues"])
        self.assertEqual({row["change"] for row in r["input_changes"]}, {"added", "removed", "modified"})
        self.assertTrue(r["layers"]["constraints"]["changed"])

    def test_missing_or_tampered_snapshot_never_infers_equality(self):
        self.engine.build("hw")
        run = self.engine.store.latest_stage("hw")["run_id"]
        path = self.engine.store.state_dir / "inputs" / (run + ".json")
        data = json.loads(path.read_text())
        data["contract"]["command"] = ["forged"]
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            analyze_impact(self.engine, "hw", run_id=run)
        path.unlink()
        r = analyze_impact(self.engine, "hw", run_id=run)
        self.assertIn("missing-input-snapshot", r["issues"])
        self.assertIsNone(r["layers"]["scripts"]["changed"])
        with self.assertRaisesRegex(ValueError, "stage and target"):
            analyze_impact(self.engine, "lint", run_id=run)

    def test_verification_only_changes_do_not_invalidate_hw(self):
        self.engine.build("hw")
        (self.root / "check.py").write_text("# second version")
        r = analyze_impact(self.engine, "hw", changed_paths=["check.py"])
        self.assertEqual(r["stage_cache"]["action"], "cache-hit")
        self.assertEqual(r["scope"]["candidate_suites"], ["short"])
        self.assertEqual(r["scope"]["direct_stages"], ["lint"])
        self.assertEqual(r["input_changes"], [])

    def test_plan_merges_chain_and_executes_each_once(self):
        p = plan_iteration(self.engine, changed_paths=["src/core.sv"])
        self.assertEqual(len(p["nodes"]), 4)
        self.assertEqual([v["id"] for v in p["nodes"] if "stage/bsp" in v["needs"]], ["stage/app"])
        self.assertEqual(set(p["reviewed_inputs"]), {"app", "bsp", "hw", "lint"})
        result = execute_iteration_plan(self.engine, p["plan_id"])
        self.assertEqual(list(result["results"]), ["stage/lint","stage/hw","stage/bsp","stage/app"])
        self.assertEqual(len(set(result["run_ids"])), 4)
        p = plan_iteration(self.engine, changed_paths=["src/core.sv"])
        self.assertEqual(sorted(n["stage"] for n in p["nodes"] if n["reuse_only"]), ["app","bsp","hw","lint"])

    def test_plan_invalidated_by_unlisted_scope_drift(self):
        for name in ("check.py", "src/extra.sv", "src/clock.xdc"):
            p = plan_iteration(self.engine, changed_paths=["src/core.sv"])
            (self.root / name).write_text("changed")
            with patch.object(self.engine, "_dispatch") as dispatch, self.assertRaisesRegex(IterationError, "Stage inputs"):
                execute_iteration_plan(self.engine, p["plan_id"])
            dispatch.assert_not_called()

    def test_early_check_cannot_silently_change_build_inputs(self):
        p = plan_iteration(self.engine, changed_paths=["src/core.sv"])
        def change(*args, **kwargs):
            (self.root / "src/generated.svh").write_text("// generated in test")
            return [{"status": "succeeded", "cache_hit":False, "run_id":"test", "stage":"lint"}]
        with patch.object(self.engine, "_execute_schedule", side_effect=change) as schedule, \
                patch.object(self.engine, "_record_validations"), patch.object(self.engine, "_dispatch") as build:
            with self.assertRaisesRegex(IterationError, "during pre-build"):
                execute_iteration_plan(self.engine, p["plan_id"])
            self.assertEqual(schedule.call_count, 1)
            build.assert_not_called()
        self.assertIn("通配符", knowledge.query("show", "BUILD-002")["item"]["check"])

    def test_required_checks_do_not_become_optional_on_hit(self):
        def checks():
            return analyze_impact(self.engine, "hw", changed_paths=["src/core.sv"], checks=True)["scope"]["checks"]
        self.assertEqual(checks()["suites"][0]["action"], "test-only")
        self.engine.validate("short")
        result = checks()
        self.assertEqual(result["suites"][0]["action"], "cache-hit")
        self.assertEqual(result["suites"][0]["basis"], "required")
        self.assertEqual(result["stages"]["lint"]["action"], "cache-hit")

    def test_candidate_already_in_mandatory_suite_is_not_suggested_twice(self):
        from dataclasses import replace
        profile = self.engine.profile
        demo = replace(profile, suites={"mandatory": ("lint",), "alias": ("lint",)},
                       iteration_policy={"fast_suites": ["mandatory"]})
        scope = _scope(demo, ["check.py"], {"linked_files": []})
        self.assertEqual(scope["covered_candidates"], {"alias": "mandatory"})
        self.assertEqual(scope["candidate_suites"], [])
        self.assertEqual(scope["rule_suites"], ["mandatory"])

    def test_scope_rejects_escape(self):
        for name in ("../state", str(self.root.parent / "outside")):
            with self.assertRaises(ValueError):
                analyze_impact(self.engine, "hw", changed_paths=[name])

    def test_suite_binding_requires_unambiguous_input(self):
        profile = self.engine.profile
        bench = {"name": "lint", "stage": None, "sources": ["check.py"],
                 "suite": "short", "iverilog_sources": []}
        from dataclasses import replace
        demo = replace(profile, project_descriptor=SimpleNamespace(tests=[bench]))
        def binding():
            return _scope(demo, ["check.py"], {"linked_files": []})["matching_benches"][0]
        self.assertEqual(binding()["binding"], "suite-and-input")
        bench["suite"] = "absent"
        self.assertEqual(binding()["binding"], "unresolved")

    def test_case_insensitive_mixed_language_chain_include_and_comments(self):
        files = {"params.svh": "// constants",
                 "leaf.sv": chr(96) + 'include "params.svh"\nmodule Leaf; always @(posedge clk or negedge rst_n) ; endmodule',
                 "bridge.vhd": "entity bridge is end; architecture a of bridge is begin u_d : entity work.LEAF port map (); end;",
                 "parent.sv": "module top; bridge #(.N(4)) u_bridge (); endmodule",
                 "other.sv": 'module other; // Leaf\n string msg = "Leaf"; /* bridge */ endmodule'}
        for name, text in files.items():
            (self.root / name).write_text(text)
        trace = trace_sources(self.root, files, ["params.svh"])
        self.assertEqual(trace["linked_files"], sorted(set(files) - {"other.sv"}))
        paths = {r["path"]: r for r in trace["files"]}
        self.assertEqual(paths["leaf.sv"]["edge_signals"], ["clk", "rst_n"])
        self.assertEqual(paths["bridge.vhd"]["instance_labels"], ["u_bridge"])
        self.assertEqual(paths["leaf.sv"]["instance_labels"], ["u_d"])

    def test_historical_paths_verify_digest_match_whole_segments_and_keep_nonworst_group(self):
        trace = {"files": [{"path": "src/core.sv", "units": ["core"], "instance_labels": ["u_regs"]}]}
        report = self.root / "timing.rpt"
        header = ("WNS(ns) TNS(ns) WHS(ns) THS(ns) WPWS(ns) TPWS(ns) TPWS Total Endpoints\n"
                  "---- ----\n0.1 0 0 2 0.1 0 0 3 0.1 0 0 3\n")
        def detail(label, slack):
            return (f"Slack (MET) : {slack}ns\n Source: top/{label}/reg/C\n Destination: top/other/D\n"
                    " Path Type: Setup\n Logic Levels: 4\n")
        report.write_text(header + detail("u_regs2", 0.1) + detail("u_regs", 0.7))
        record = {"outputs": {report.name: sha256_file(report)}}
        self.assertTrue(timing_links(self.engine, record, trace))
        self.assertEqual([m["slack_ns"] for m in trace["historical_segment_matches"]], [0.7])
        report.write_text(header)
        self.assertFalse(timing_links(self.engine, record, trace))
        self.assertEqual(trace["total_segment_matches"], 0)

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_git_staged_unicode_rename_untracked_and_unborn_head(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)
        git("init", "-q")
        git("add", ".")
        self.assertIn("src/core.sv", _git_changes(self.root, None))
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
        git("mv", "src/core.sv", "src/核心 2.sv")
        (self.root / "notes.md").write_text("new")
        self.assertEqual(_git_changes(self.root, None), sorted(["notes.md", "src/core.sv", "src/核心 2.sv"]))
        with self.assertRaises(IterationError):
            _git_changes(self.root, "--invalid-option")
