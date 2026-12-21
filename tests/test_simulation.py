import json
import shutil
import tempfile
import unittest
from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fpga_flow.knowledge import query
from fpga_flow.sim_compare import compare
from fpga_flow.sim_contract import identities, load
from fpga_flow.sim_history import database, fetch
from fpga_flow.simulation import simulate
from fpga_flow.study_review import _policy, study


class TestComparison(unittest.TestCase):
    trace = {"fields": ["valid", "data"], "valid_when": {"data": "valid"}}

    def test_inactive_only(self):
        result = compare(["SAMPLE 0 xz"], ["SAMPLE 0 00"], self.trace)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["raw_mismatch_cycles"], 1)
        self.assertEqual(result["inactive_differences"], {"data": 1})
        self.assertEqual(query("show", "BUILD-012")["item"]["stage"], "verification")

    def test_faults(self):
        for a, b, reason in [("1 10", "1 11", "value"), ("1 x0", "1 x0", "active-unknown"),
                             ("x 00", "x 00", "invalid-control"), ("0 00", "0 1", "width"),
                             ("0 1", "0 1", "width"), ("0 01", "1 01", "value")]:
            with self.subTest(a=a, b=b):
                result = compare(["SAMPLE 0 00", "SAMPLE "+a], ["SAMPLE 0 00", "SAMPLE "+b], self.trace)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["first_divergence"]["cycle"], 2)
                self.assertEqual(result["first_divergence"]["reason"], reason)

    def test_missing_samples(self):
        self.assertEqual(compare([], [], self.trace)["status"], "failed")
        self.assertEqual(compare([], ["SAMPLE 1 01"], self.trace)["first_cycle"], 1)
        with self.assertRaises(ValueError):
            compare(["SAMPLE 0 ?"], [], self.trace)


class TestStopping(unittest.TestCase):
    config = {"objectives": {"lut": "minimize", "wns": "maximize"}, "variants": ["a","b"]}

    def report(self):
        return {"status": "proposed", "trial": {}, "candidate_id": "next", "accepted": 4,
                "trials": [{"status": "passed", "params": {"variant": v}, "metrics":
                            {"lut": i, "wns": 1, "ignored": n}}
                           for n, (v,i) in enumerate(zip("abab", [2,3,3,2]))]}

    def test_duplicate_policy(self):
        data = _policy(self.report(), self.config, 2, 4)
        self.assertEqual(data["status"], "early-stopped")
        self.assertNotIn("candidate_id", data)
        self.assertNotIn("trial", data)
        for patience, minimum in ((0,4),(3,4),(1,5)):
            self.assertFalse(_policy(self.report(), self.config, patience, minimum)["early_stop"]["would_stop"])
        for effect in ("rejected", "new", "uncovered"):
            r = self.report()
            if effect == "rejected":
                r["trials"][2]["status"] = "rejected"
            elif effect == "new":
                r["trials"][-1]["metrics"]["wns"] += .001
            else:
                for t in r["trials"]:
                    t["params"]["variant"] = "a"
            self.assertEqual(_policy(r, self.config, 2, 4)["status"], "proposed")

    def test_stops_inside_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"search.json").write_text(json.dumps(self.config))
            after = dict(self.report(), design="same", new_attempts=1)
            before = dict(after, trials=after["trials"][:-1], accepted=3)
            with patch("fpga_flow.study_review._execute", side_effect=[before,after]) as execute, \
                 patch("fpga_flow.study_review._audit", side_effect=lambda r,x:x), \
                 patch("fpga_flow.study_review._archive"):
                result = study(SimpleNamespace(profile=SimpleNamespace(root=root)), "search.json", "run", 8, 2)
                self.assertEqual(result["new_attempts"], 1)
                self.assertEqual(result["status"], "early-stopped")
                self.assertEqual(execute.call_count, 2)


@unittest.skipUnless(find_spec("jsonschema"), "simulation extra")
class TestSimulation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.engine = SimpleNamespace(profile=SimpleNamespace(root=self.root),
            store=SimpleNamespace(_safe_output_path=lambda *a: self.root.joinpath("build", *a)),
            _mutation_guard=lambda _: nullcontext())
        self.source = self.root/"tb.sv"
        self.source.write_text("""module tb;
            integer seed;
            initial begin
                if (!$value$plusargs("SEED=%d",seed)) $fatal;
                if (seed == 13) begin
                    $dumpfile("failure.vcd"); $dumpvars(0,tb);
                    #2; $fatal(1,"injected");
                end
                $display("SAMPLE 1 01");
                $display("SIM_PASS %d", seed);
                $finish;
            end
        endmodule
        """)
        self.spec = {"top":"tb","sources":["tb.sv"],"pass":"SIM_PASS","backends":["iverilog"],
                     "seed_port":"SEED","four_state":False,"vendor":False,"trace":TestComparison.trace}
        self.save()

    def save(self, **overrides):
        (self.root/"simulation.json").write_text(json.dumps({"version":1,"suites":{"demo":self.spec|overrides}}))

    def sim(self, op="run", **kwargs):
        return simulate(self.engine, op, suite="demo", **kwargs)

    def test_unsupported(self):
        self.save(backends=["verilator","ghdl","iverilog"], four_state=True, vendor=True)
        cfg = load(self.root,"demo")
        self.assertIn("four-state-required", cfg["providers"]["verilator"]["blocked"])
        self.assertIn("language", cfg["providers"]["ghdl"]["blocked"])
        self.assertIn("vendor-models", cfg["providers"]["iverilog"]["blocked"])
        with self.assertRaises(ValueError):
            self.sim()
        self.save()
        with patch("shutil.which",return_value=None), self.assertRaisesRegex(ValueError, "missing-tools"):
            self.sim()
        self.assertFalse((self.root/"build").exists())

    @unittest.skipUnless(all(shutil.which(k) for k in ("verilator","g++","make")), "Verilator needed")
    def test_compare_failure_and_replay(self):
        self.need_icarus()
        self.save(backends=["iverilog","verilator"])
        self.source.write_text("""module tb;
            initial begin
                $display("SAMPLE 0 00");
                `ifdef __ICARUS__
                    $display("SAMPLE 1 10");
                `else
                    $display("SAMPLE 1 11");
                `endif
                $display("SIM_PASS");
                $finish;
            end
        endmodule
        """)
        first = self.sim("compare",seeds=[19])
        self.assertEqual(first["status"],"failed")
        self.assertTrue(all(row["status"] == "passed" for row in first["executions"]),first)
        pair = first["comparisons"][0]
        self.assertEqual(pair["first_divergence"]["cycle"],2)
        again = self.sim("replay",run_id=pair["id"])
        self.assertEqual(again["status"],"failed")
        self.assertEqual(again["comparisons"][0]["first_divergence"],pair["first_divergence"])
        self.assertTrue(all(r["commands_launched"] and r["seed"] == 19 for r in again["executions"]))


    def need_icarus(self):
        if not (shutil.which("iverilog") and shutil.which("vvp")):
            self.skipTest("Icarus needed")

    def test_hash_boundaries(self):
        self.need_icarus()
        v = self.root/"stim.dat"
        self.save(vectors=["stim.dat"])
        v.write_text("0")
        def keys(seed):
            return identities(load(self.root,"demo"),"iverilog",seed)
        k = keys(1)
        v.write_text("1")
        for other in (keys(1), keys(2)):
            self.assertEqual(k["compile"], other["compile"])
            self.assertEqual(k["elaborate"], other["elaborate"])
            self.assertNotEqual(k["run"], other["run"])
        self.source.write_text(self.source.read_text()+"\n")
        self.assertNotEqual(k["compile"], keys(1)["compile"])

    def test_parallel_and_cache(self):
        self.need_icarus()
        self.assertFalse(self.sim("plan")["commands_launched"])
        self.assertFalse((self.root/"build").exists())
        runs = self.sim(seeds=[1,2,3], jobs=4, memory=512)
        self.assertLessEqual(runs["worker_limit"],2)
        self.assertEqual(runs["status"],"passed",runs)
        self.assertEqual(runs["measurements"]["iverilog"]["compile"]["samples"],1)
        self.assertEqual(runs["measurements"]["iverilog"]["run"]["samples"],3)
        self.assertTrue(runs["executions"][1]["stages"][0]["cache_hit"])
        base = self.root/"build/simulation-v1/cache"
        shutil.rmtree(base/"compile")
        cached = self.sim(seeds=[3])
        self.assertFalse(cached["commands_launched"])
        self.assertEqual(cached["measurements"]["iverilog"]["run"]["samples"],3)
        for p in (base/"run").glob("*/payload/run0.log"):
            p.write_text("changed")
        with self.assertRaisesRegex(ValueError,"Changed run"):
            self.sim(seeds=[3])

    def test_failure_replay(self):
        self.need_icarus()
        bad = self.sim(seeds=[13])
        self.assertEqual(bad["status"], "failed")
        row = bad["executions"][0]
        self.assertIn("run/failure.vcd",row["witness_sha256"])
        uid = row["id"]
        again = self.sim("replay",run_id=uid)
        self.assertEqual(again["status"],"failed")
        self.assertTrue(again["commands_launched"])
        self.assertEqual(again["executions"][0]["seed"],13)
        self.assertEqual(self.sim("history")["entries"][0]["replay_of"],uid)
        self.assertFalse((self.root/"build/simulation-v1/cache/run").exists())
        self.source.write_text(self.source.read_text()+"\n")
        with self.assertRaisesRegex(ValueError, "identity changed"):
            self.sim("replay", run_id=uid)
        with database(self.engine, True) as db:
            db.execute("UPDATE experiments SET payload='{}'")
        with self.assertRaisesRegex(ValueError,"damaged"):
            fetch(self.engine,uid)

    def test_zero_exit_without_marker(self):
        self.need_icarus()
        self.save(**{"pass":"OTHER_MARKER"})
        self.assertIn("Missing pass marker",self.sim()["executions"][0]["detail"])

    def test_benchmark(self):
        self.need_icarus()
        result = self.sim("benchmark",repeat=2)
        self.assertEqual(result["status"],"passed")
        self.assertEqual(result["measurements"]["iverilog"]["run"]["samples"],2)
        self.assertFalse(self.sim("plan")["candidates"]["iverilog"]["uses_cold_start_prior"])
        with self.assertRaisesRegex(ValueError,"two backends"):
            self.sim("compare")


    def test_invalid_contract(self):
        for change in ({"script":"bad"}, {"timeout":0}, {"backends":["unknown"]},
                       {"trace":{"fields":["v"],"valid_when":{"v":"v"}}}):
            self.save(**change)
            with self.assertRaises(ValueError):
                load(self.root,"demo")
        self.save()
        self.source.write_text('$readmemh("data", mem);')
        with self.assertRaisesRegex(ValueError, "dependencies"):
            self.sim()

    def test_limits(self):
        for args in ({"jobs":0},{"jobs":17},{"memory":128},{"seeds":[1,1]},
                     {"seeds":[-1]}, {"seeds":[2**31]}, {"repeat":2}):
            with self.assertRaises(ValueError):
                self.sim(**args)
        self.assertFalse((self.root/"build").exists())
