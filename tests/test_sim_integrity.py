"""Fault injections for evidence reuse, bounded comparison and history compatibility."""
from contextlib import nullcontext
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow.sim_compare import compare, validate_trace
from fpga_flow.sim_contract import identities, load
from fpga_flow.sim_history import database, eligibility, history, record
from fpga_flow.simulation import simulate


class TestTraceV2(unittest.TestCase):
    trace = dict(version=2, mode="cycle", domain="clk", count=3, fields=["stimulus", "valid", "data"],
                 widths=[2, 1, 3], valid_when={"data": "valid"})
    lines = ["SAMPLE2 clk 0 1 1 01 1 110", "SAMPLE2 clk 0 2 2 10 0 xxx",
             "SAMPLE2 clk 1 3 3 11 1 111", "END2 clk 3"]

    def test_omission_duplicates_and_bad_anchors(self):
        a, b, c, end = self.lines
        self.assertEqual(compare(self.lines, self.lines, self.trace)["status"], "passed")
        for lines in ([a,c,end], [a,b,b,c,end], [a,c,b,end], [a,b,"END2 clk 2"],
                      [a,b,c], [a,b,c,end,end], [a,b,c.replace("clk 1","clk 2"),end],
                      [a,b,c.replace(" 3 3 "," 3 4 "),end], [a,b,c.replace("clk","cpu"),end],
                      [a,b,c+"0",end]):
            with self.subTest(lines=lines):
                self.assertEqual(compare(lines, lines, self.trace)["status"], "failed")
                with self.assertRaises(ValueError):
                    validate_trace(lines, self.trace)

    def test_truncation_keeps_first_divergence(self):
        trace = compare(self.lines, [self.lines[0][:-1]+"1"], self.trace)
        self.assertEqual(trace["status"], "failed")
        self.assertEqual(trace["first_divergence"]["cycle"], 1)
        self.assertEqual(trace["first_cycle"], 2)
        self.assertIn("length", [s["reason"] for s in trace["structure_errors"]])

    def test_validity_and_stimulus(self):
        a,b,c,end = self.lines
        inactive = compare(self.lines, [a,b[:-3]+"010",c,end], self.trace)
        self.assertEqual(inactive["status"], "passed")
        self.assertEqual(inactive["raw_mismatch_cycles"], 1)
        self.assertEqual(inactive["scope"], "cycle")
        self.assertEqual(compare(self.lines, [a.replace("01 1","00 1"),b,c,end],
                                 self.trace)["first_divergence"]["field"], "stimulus")
        bad = [a,b.replace("0 xxx","x xxx"),c,end]
        self.assertEqual(compare(bad,bad,self.trace)["status"], "failed")
        with self.assertRaisesRegex(ValueError,"active-unknown"):
            validate_trace(bad,self.trace)

    def test_transaction_latency_is_bounded(self):
        trace = dict(self.trace, mode="transaction", latency=[2,4], count=1)
        def sample(cycle, origin=3):
            return [f"SAMPLE2 clk 0 1 {cycle} {origin} 01 1 111","END2 clk 1"]
        self.assertEqual(compare(sample(5),sample(7),trace)["status"],"passed")
        for y in (sample(8), sample(7,4), sample(3)):
            self.assertEqual(compare(sample(5),y,trace)["status"],"failed")

    def test_frame_crc_scope(self):
        trace = dict(self.trace,mode="frame",count="dynamic")
        lines = ["SAMPLE2 clk 0 1 222 01 1 111","END2 clk 1"]
        self.assertEqual(validate_trace(lines,trace)["scope"],"frame")
        self.assertEqual(compare(lines,[lines[0][:-1]+"0",lines[1]],trace)["status"],"failed")


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.engine = SimpleNamespace(profile=SimpleNamespace(root=self.root),
            store=SimpleNamespace(_safe_output_path=lambda *a: self.root.joinpath("build",*a)),
            _mutation_guard=lambda _:nullcontext())


class TestLedger(Fixture):
    def test_optional_tables_and_concurrent_writers(self):
        from concurrent.futures import ThreadPoolExecutor
        self.assertFalse(history(self.engine)["entries"])
        self.assertFalse((self.root/"build").exists())
        lab = self.root/"build/lab"
        lab.mkdir(parents=True)
        path = lab/"implementation.sqlite3"
        conn = sqlite3.connect(path)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE attempts(run_id TEXT PRIMARY KEY, stage TEXT, target TEXT, digest TEXT, entry TEXT)")
        self.assertFalse(history(self.engine)["entries"])
        self.assertEqual(conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),
                         [("attempts",)])
        def write(index):
            return record(self.engine,"proof","suite","proof","subject",{"status":"passed"},str(index))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write, range(10)))
        self.assertEqual(len(history(self.engine)["entries"]),10)
        conn.execute("UPDATE experiments SET digest='bad' WHERE id='9'")
        conn.commit()
        with self.assertRaisesRegex(ValueError,"Damaged"):
            history(self.engine)


@unittest.skipUnless(find_spec("jsonschema"), "simulation extra")
class TestEvidence(Fixture):
    def setUp(self):
        super().setUp()
        self.source = self.root/"tb.sv"
        self.source.write_text("module tb; endmodule")
        self.bindir = self.root/"bin"
        self.bindir.mkdir()
        for tool in ("vvp","iverilog","xvlog","xelab","xsim"):
            (self.bindir/tool).write_text(tool)
        self.glbl = self.root/"data/verilog/src/glbl.v"
        self.glbl.parent.mkdir(parents=True)
        self.glbl.write_text("module glbl; endmodule")
        self.mock = patch("shutil.which",side_effect=lambda k: str(self.bindir/k) if (self.bindir/k).exists() else None)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.code = 0
        self.calls = []
        def fake(work,label,args,timeout):
            self.calls.append((label,args))
            if label.startswith("compile"):
                (work/"model.vvp").write_text("program")
                (work/"xsim.dir").mkdir(exist_ok=True)
                (work/"xsim.dir/model").write_text("program")
            text = "SAMPLE 0\nSIM_PASS\n"
            if Path(args[0]).name == "xsim":
                text = text.replace("SAMPLE 0","SAMPLE 1")
            (work/(label+".log")).write_text(text)
            return {"log":label+".log","exit":self.code if label.startswith("run") else 0,
                    "elapsed_seconds":0.001}
        run = patch("fpga_flow.sim_backend.run_step",side_effect=fake)
        run.start()
        self.addCleanup(run.stop)
        self.manifest()

    def manifest(self, **changes):
        spec = {"sources":["tb.sv"],"top":"tb","pass":"SIM_PASS","backends":["iverilog"],
                "four_state":False,"vendor":False,"seed_port":"SEED","trace":{"fields":["x"]}}
        (self.root/"simulation.json").write_text(json.dumps({"version":1,"suites":{"s":spec|changes}}))

    def sim(self, operation="run", **options):
        return simulate(self.engine,operation,suite="s",**options)

    def test_failed_fresh_run_freezes_cache(self):
        before = self.sim()
        self.code = 1
        failure = self.sim(fresh=True)
        self.assertEqual(failure["executions"][0]["status"], "failed")
        self.assertEqual(failure["status"], "conflict")
        key = before["candidates"]["iverilog"]["keys"][0]["run"]
        state = eligibility(self.engine,key)
        self.assertEqual(state["pass_id"],before["executions"][0]["id"])
        self.assertEqual(state["failed_id"],failure["executions"][0]["id"])
        self.code = 0
        later = self.sim()
        self.assertEqual(later["status"],"conflict")
        self.assertFalse(later["commands_launched"])
        self.assertEqual(self.sim(fresh=True)["status"],"conflict")
        self.source.write_text(self.source.read_text()+"\n")
        self.assertEqual(self.sim()["status"],"passed")

    def test_unknown_after_timeout_and_kill(self):
        for i, code in enumerate(("timeout",-9,137)):
            self.code = 0
            self.sim(seeds=[i])
            self.code = code
            unknown = self.sim(seeds=[i],fresh=True)
            self.assertEqual(unknown["status"],"incomplete")
            self.assertEqual(unknown["executions"][0]["failure_kind"],"infrastructure")
            self.assertEqual(self.sim(seeds=[i])["status"],"incomplete")
            self.code = 0
            self.assertEqual(self.sim(seeds=[i],fresh=True)["status"],"passed")

    def test_glbl_is_compile_input(self):
        def keys():
            return identities(load(self.root,"s"),"xsim",1)
        self.manifest(backends=["xsim"])
        base = keys()
        self.manifest(backends=["xsim"],vendor=True)
        vendor = keys()
        self.glbl.write_text("module glbl; wire a; endmodule")
        changed = keys()
        for stage in base:
            self.assertEqual(len({base[stage],vendor[stage],changed[stage]}),3)

    def test_costs_survive_hits_and_vector_change(self):
        (self.root/"vector").write_text("1")
        self.manifest(vectors=["vector"])
        first = self.sim()
        for _ in range(100):
            self.assertFalse(self.sim()["commands_launched"])
        (self.root/"vector").write_text("2")
        second = self.sim()
        self.assertTrue(second["executions"][0]["stages"][0]["cache_hit"])
        self.assertEqual(first["command_seconds"], .002)
        self.assertIn("wall_seconds",second)
        self.assertEqual(second["measurements"]["iverilog"]["compile"]["samples"],1)
        self.assertEqual(second["measurements"]["iverilog"]["run"]["samples"],1)

    def test_fast_comparison_and_full_collection(self):
        self.manifest(backends=["iverilog","xsim"])
        fast = self.sim("compare",seeds=[1,2,3],jobs=4)
        self.assertEqual(fast["status"],"failed")
        self.assertEqual(fast["undispatched"],4)
        self.assertEqual(len(fast["executions"]),2)
        full = self.sim("compare",seeds=[1,2,3],mode="full",jobs=4)
        self.assertEqual(full["status"],"failed")
        self.assertEqual(full["undispatched"],0)
        self.assertEqual(len(full["comparisons"]),3)

    def test_subject_subset_and_trace_rules(self):
        self.manifest(design_sources=["other.sv"])
        with self.assertRaises(ValueError):
            self.sim("plan")
        self.manifest(design_sources=["tb.sv"],trace=TestTraceV2.trace)
        self.assertIn("tb.sv",self.sim("plan")["subject_sources"])
        self.manifest(trace=dict(TestTraceV2.trace,widths=[1,2,3]))
        with self.assertRaises(ValueError):
            self.sim("plan")

    def test_zero_remaining_budget_prevents_launch(self):
        result = self.sim(deadline=0)
        self.assertEqual(result["status"],"incomplete")
        self.assertEqual(result["undispatched"],1)
        self.assertFalse(self.calls)


    def test_corrupt_table(self):
        with database(self.engine,True) as db:
            db.execute("ALTER TABLE experiments RENAME COLUMN payload TO other")
        with self.assertRaisesRegex(ValueError,"Damaged"):
            history(self.engine)
