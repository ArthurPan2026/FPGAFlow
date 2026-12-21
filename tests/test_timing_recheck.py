import json
from contextlib import nullcontext
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow.attempt_cost import comparison, _event_rows
from fpga_flow.fingerprint import sha256_file
from fpga_flow.impl_history import history
from fpga_flow.timing_recheck import recheck, _endpoint_review, _summary, SCRIPT


HEADER = ("WNS(ns) TNS(ns) TNS Failing Endpoints TNS Total Endpoints WHS(ns) THS(ns) THS Failing Endpoints "
          "THS Total Endpoints WPWS(ns) TPWS(ns) TPWS Failing Endpoints TPWS Total Endpoints")
BASE = ("| Design : foo\n| Device : 7z020-clg400\n| Speed File : -1 PROD\n"
        "| Design State : Physopt postRoute\n| Tool Version : Vivado v.2025.2 Build 123\n"
        "| Command : report_timing_summary -delay_type min_max -file report\n"
        + "\n"*9 + HEADER + "\n---\n" + "0.500 0.000 0 1 0.300 0.000 0 1 0.430 0.000 0 1\n")


class TimingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = SimpleNamespace(run_path=lambda run:self.root/run/"run.json",
            _safe_output_path=lambda *names:self.root.joinpath("build", *names),
            read_run_record=lambda uid:self.row, list_runs=lambda **kw:[])
        profile = SimpleNamespace(root=self.root, project_id="P", stages={"h":True})
        self.engine = SimpleNamespace(store=self.store, profile=profile, _target=lambda *_:"t",
                                      _mutation_guard=lambda *a:nullcontext())
        self.row = {"stage":"h", "status":"succeeded", "inputs":{"a.xdc":"4"*64}, "fingerprint":"f"*64,
                    "tool_versions":{"vivado":"v2025.2 SW Build 123"}, "outputs":{}}
        spec = dict(version=1, project="P", stage="h", part="xc7z020clg400-1", top="foo",
                    policy="test.toml", scenario_script="analyzer.tcl")
        (self.root/"timing-scenes.json").write_text(json.dumps(spec))
        for name, text in [("test.toml","profiles=[]"),("analyzer.tcl","a")]:
            (self.root/name).write_text(text)
            self.row["inputs"][name] = sha256_file(self.root/name)
        state = dict(schema_version=1,design_fingerprint="b"*64,vivado_version="2025.2",
                     checkpoints={"routed":{"sha256":"a"*64,"path":"top.dcp","size":40}})
        self.save("work/state/hardware_design_resume.json",json.dumps(state))
        self.report = self.save("work/reports/timing_summary.rpt",BASE)

    def save(self, name, content):
        path = self.root/"run"/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        self.row["outputs"]["run/"+name] = sha256_file(path)
        return path

    @patch("fpga_flow.timing_recheck._run", side_effect=AssertionError("No EDA allowed"))
    def test_cache_and_limits(self, process):
        ok = recheck(self.engine,"run")
        self.assertEqual(ok["status"],"passed",ok)
        reject = recheck(self.engine,"run",min_setup=.6)
        self.assertEqual(reject["status"],"failed")
        one, two = ok["scenarios"][0], reject["scenarios"][0]
        self.assertEqual(one["evidence_id"],two["evidence_id"])
        self.assertNotEqual(one["decision_id"],two["decision_id"])
        for params in ({"digits":4}, {"min_hold":.1001}, {"scenarios":["unlisted"]},
                       {"min_hold":float("nan")}, {"scenarios":["global","global"]},
                       {"generate":True,"checkpoint":"top.dcp","dcp_sha256":"b"*64}):
            self.assertEqual(recheck(self.engine,"run",**params)["status"],"blocked")
        self.report.write_text(BASE+"modified")
        self.assertEqual(recheck(self.engine,"run")["status"],"blocked")
        self.report.unlink()
        self.assertEqual(recheck(self.engine,"run")["status"],"blocked")
        process.assert_not_called()

    def test_scope(self):
        for a,b in [("foo","other"),("Build 123","Build 999"),("postRoute","postSynth"),
                    ("report","/profile-scenarios/other/report"),("clg400","clg450")]:
            self.save("work/reports/timing_summary.rpt", BASE.replace(a,b))
            self.assertEqual(recheck(self.engine,"run")["status"],"blocked")
        self.report.write_text(BASE)
        with self.assertRaisesRegex(ValueError,"scenario"):
            _summary(self.report,dict(top="foo",part="xc7z020clg400-1",release="2025.2",
                                      build="123",archive_profile="other"))

    def test_pin_exception(self):
        rule = dict(clock="C", check_type="Min Period", lib_pin="SER/CLK", slack_ns=-.2,
                    slack_tolerance_ns=.0001,expected_endpoint_suffixes=["a/CLK","b/CLK"])
        data = "Clock Name: C\n"+"".join(
            f"Min Period n/a SER/CLK n/a 1.0 0.8 -0.200 loc top/{p}/CLK\n" for p in ("a","b"))
        self.assertTrue(_endpoint_review(data,rule,2)["matched"])
        for a,b in [("a/CLK","b/CLK"),("b/CLK","ab/CLK"),("C\n","D\n"),("-0.200","-0.300"),
                    ("SER/CLK","SER/O"),("Min Period","Max Period")]:
            self.assertFalse(_endpoint_review(data.replace(a,b),rule,2)["matched"])
        self.assertFalse(_endpoint_review(data,rule,3)["matched"])

    def test_tcl_has_no_constructive_actions(self):
        text = SCRIPT.read_text()
        self.assertIn("open_checkpoint input.dcp",text)
        self.assertNotRegex(text, r"\b(synth_design|launch_runs|opt_design|phys_opt_design|source|place_design|"
                                  r"route_design|write_bitstream|write_hw_platform|write_checkpoint|exec|eval)\b")

    def test_optional_table(self):
        path = self.store._safe_output_path("lab","implementation.sqlite3")
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE experiments (id TEXT)")
        db.close()
        digest = sha256_file(path)
        self.assertEqual(history(self.engine,"h")["records"],0)
        self.assertEqual(digest,sha256_file(path))
        self.assertEqual(history(self.engine,"h",refresh=True)["records"],0)
        with sqlite3.connect(path) as db:
            tables = {s[0] for s in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        db.close()
        self.assertEqual(tables,{"experiments","attempts"})
        with self.assertRaises(ValueError):
            history(self.engine,"h",max_attempts=3)

    def test_attempt_cost(self):
        lines = ["FPGA_FLOW_IMPL_BEGIN mode=incremental change=local part=P scope=gate reference=D unix_ms=1000",
                 "FPGA_FLOW_IMPL_STOP mode=incremental unix_ms=31000 reason=hold",
                 "FPGA_FLOW_IMPL_BEGIN mode=clean change=local part=P scope=gate unix_ms=31000",
                 "FPGA_FLOW_IMPL_PASS mode=clean unix_ms=131000",
                 "FPGA_FLOW_IMPL_BEGIN mode=incremental change=local part=P scope=gate reference=D unix_ms=141000",
                 "FPGA_FLOW_IMPL_PASS mode=incremental unix_ms=221000"]
        attempts = _event_rows(lines)
        self.assertEqual([a["elapsed_seconds"] for a in attempts],[30,100,80])
        row = dict(stage="h",target="T",tools={"vivado":"V"},attempts=attempts)
        self.assertIsNone(comparison([row],2)["cohorts"][0]["forecast"])
        self.assertIsNone(comparison([row]*5,1)["cohorts"][0]["forecast"])
        prediction = comparison([row]*5,2)["cohorts"][0]["forecast"]
        self.assertEqual(prediction["incremental_then_clean_seconds"],105)
        attempts[1]["change"] = "other"
        self.assertTrue(all(g["forecast"] is None for g in comparison([row]*5,2)["cohorts"]))
        self.assertIsNone(_event_rows(["FPGA_FLOW_IMPL_BEGIN mode=clean"])[0]["elapsed_seconds"])

    def test_runner_receipts(self):
        from fpga_flow.runner import run_command
        from fpga_flow.attempt_cost import boundaries
        import sys
        root = self.root/"run"
        command = ("import time,sys; print('FPGA_FLOW_IMPL_BE',end='',flush=True);"
                   "time.sleep(.02);print('GIN mode=incremental change=local scope=gate part=P reference=D',flush=True);"
                   "time.sleep(.05);print('FPGA_FLOW_IMPL_STOP mode=incremental reason=hold',file=sys.stderr,flush=True)")
        out = run_command([sys.executable,"-B","-c",command],cwd=root,log_dir=root,timeout_seconds=15)
        self.assertTrue(out.succeeded)
        self.assertTrue(out.stdout.startswith("FPGA_FLOW_IMPL_BEGIN mode=incremental"))
        self.assertTrue(out.stderr.startswith("FPGA_FLOW_IMPL_STOP mode=incremental"))
        record = dict(run_id="run",status="failed",started_at_utc=out.started_at_utc,
                      completed_at_utc=out.completed_at_utc,
                      evidence={"run/"+name:sha256_file(root/name)
                                for name in ("stdout.log","stderr.log","execution.json")})
        rows = boundaries(self.engine,record)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["status"],"failed")
        self.assertEqual(rows[0]["timing_source"],"runner-receipt")
        self.assertGreater(rows[0]["elapsed_seconds"],0)
        (root/"execution.json").write_text("{}")
        self.assertEqual(boundaries(self.engine,record),[])
