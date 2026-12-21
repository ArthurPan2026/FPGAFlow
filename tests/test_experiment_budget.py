import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from fpga_flow import experiment_budget as eb
from fpga_flow.authority import authorized
from fpga_flow.fingerprint import sha256_json
from fpga_flow.engine import FlowEngine
from fpga_flow.intake import project_manifest_template
from unittest.mock import patch
import os


class ExperimentTests(unittest.TestCase):
    def test_actual_tiles(self):
        from fpga_flow.physical_query import bram_occupancy
        a=dict(site="RAMB18_X3Y10",type="RAMB18E1")
        b=dict(site="RAMB18_X3Y11",type="RAMB18E1")
        c=dict(site="RAMB36_X3Y7",type="RAMB36E1")
        self.assertEqual(bram_occupancy("xc7z020",[a,b,c])["occupied_tiles"],2)
        row=bram_occupancy("xc7z020",[a,c])
        self.assertEqual((row["tile_equivalents"],row["occupied_tiles"],row["half_occupied"]),(1.5,2,1))
        self.assertIsNone(bram_occupancy("xc7z020",[a,dict(c,site="RAMB36_X3Y5")])["occupied_tiles"])
        self.assertIsNone(bram_occupancy("xc7z020",[dict(a,site=None)])["occupied_tiles"])
        self.assertIsNone(bram_occupancy("xczu",[a,b])["occupied_tiles"])
    def test_cost_replay(self):
        from fpga_flow.design_review import review
        rows=[dict(id=k,context="c",seconds=2,value=v,feasible=k!="x")
              for k,v in (("base",100),("x",20),("b",60))]
        inputs=dict(observations=rows,baseline="base",orders={"one":["x","b"],"two":["b","x"]},
                    attempts=2,seconds=5)
        r=review("search",inputs)
        self.assertEqual(r["orders"]["one"]["observed_regret"],40)
        self.assertEqual(r["orders"]["two"]["observed_regret"],0)
        self.assertIsNone(review("search",dict(inputs,seconds=1))["orders"]["one"]["observed_regret"])
        with self.assertRaises(ValueError):
            review("search",dict(inputs,orders={"a":["x","x"]}))
        rows[-1]["context"]="other"
        with self.assertRaises(ValueError):
            review("search",inputs)

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        (self.base/"local.toml").write_text("")
        m=patch.dict(os.environ,{"FPGA_FLOW_STATE_ROOT":str(self.base/"state"),
               "FPGA_FLOW_LOCAL_CONFIG":str(self.base/"local.toml")})
        m.start()
        self.addCleanup(m.stop)
        self.a=self.create("one")
        self.b=self.create("two")

    def create(self,name):
        folder=self.base/name
        folder.mkdir()
        self.cfg=dict(account="shared",ceiling=1,stages=[])
        (folder/"implementation-budget.json").write_text(json.dumps(self.cfg))
        return SimpleNamespace(profile=SimpleNamespace(root=folder,stages={}))

    def test_contention(self):
        def run(item):
            try:
                eb.charge(item,self.cfg,"study" if item is self.a else "staged","test")
                return 1
            except ValueError as e:
                self.assertIn("exhausted",str(e))
                return 0
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,[self.a,self.b])),1)
        self.assertEqual(eb.balance(self.b)["remaining"],0)
        self.assertEqual(len(eb.balance(self.a)["recent"]),1)
        with self.assertRaisesRegex(ValueError,"exhausted"):
            eb.charge(self.b,self.cfg,"stage:route","test")

    def test_drift(self):
        eb.charge(self.a,self.cfg,"staged","1")
        path=self.b.profile.root/"implementation-budget.json"
        path.write_text(json.dumps(dict(self.cfg,ceiling=2)))
        with self.assertRaisesRegex(ValueError,"ceiling"):
            eb.balance(self.b)
        with authorized(self.b,dict(mode="optimization",implementation_budget=self.cfg)):
            with self.assertRaises(ValueError):
                eb.policy(self.b)
            path.unlink()
            with self.assertRaises(ValueError):
                eb.policy(self.b)
        path.write_text('{"account":"a","stages":[],"ceiling":1,"ceiling":5}')
        with self.assertRaises(ValueError):
            eb.balance(self.b)

    def test_brief(self):
        root=self.a.profile.root
        cfg=root/"fpga-project.toml"
        cfg.write_text(project_manifest_template({"project_root":str(root),"summary":{}},project_id="example"),encoding="utf8")
        e=FlowEngine.from_file(cfg)
        b=eb.brief(e)
        self.assertFalse(b["lock_busy_or_unavailable"])
        self.assertFalse((self.base/".fpga-flow-implementations.sqlite3").exists())
        with e._mutation_guard("abc"):
            self.assertEqual(eb.brief(e)["next_action"],"inspect-lock-before-dispatch")
        self.assertFalse(eb.brief(e)["lock_busy_or_unavailable"])
        with self.assertRaises(ValueError):
            eb.brief(e,limit=0)

    def test_command_stage_charges_only_on_miss(self):
        from test_engine import _write_profile,_count_stage
        from fpga_flow.config import load_profile
        from fpga_flow.engine import FlowError
        root=self.a.profile.root
        cfg=_write_profile(root,{"hardware":_count_stage("out/hardware.bit")})
        (root/"implementation-budget.json").write_text(json.dumps(dict(self.cfg,stages=["hardware"])))
        e=FlowEngine(load_profile(cfg))
        e.build("hardware")
        e.build("hardware")
        self.assertEqual(eb.balance(self.b)["spent"],1)
        with self.assertRaisesRegex(FlowError,"budget exhausted"):
            e.build("hardware",force=True)
        self.assertEqual((root/"out/counter.txt").read_text(),"1")

    def test_interrupted_owner_cannot_refund(self):
        from fpga_flow.authority import authorized
        with self.assertRaisesRegex(RuntimeError,"worker interrupted"):
            with authorized(self.a,dict(mode="study",implementation_budget=self.cfg)):
                eb.charge(self.a,self.cfg,"study","trial1")
                raise RuntimeError("worker interrupted")
        self.assertEqual(eb.balance(self.b)["remaining"],0)
        with self.assertRaisesRegex(ValueError,"exhausted"):
            with authorized(self.b,dict(mode="optimization",implementation_budget=self.cfg)):
                eb.charge(self.b,self.cfg,"staged","trial2")

    def test_staged_resume_and_report(self):
        from test_staged import StagedTests
        scenario=StagedTests()
        scenario.setUp()
        self.addCleanup(scenario.doCleanups)
        # Keep the workspace ledger under this fixture's isolated parent.
        scenario.root=self.a.profile.root
        scenario.engine.profile.root=scenario.root
        (scenario.root/"gate.v").write_text("module gate; endmodule")
        (scenario.root/"timing.xdc").write_text("create_clock -name clk -period 10.000 [get_ports clk]\n")
        self.assertEqual(scenario.execute()["status"],"passed")
        self.assertEqual(eb.balance(self.b)["spent"],1)
        self.assertTrue(scenario.execute(max_implementations=0)["cache_hit"])
        self.assertEqual(scenario.execute(start="report",report_paths=2,max_implementations=0)["status"],"passed")
        self.assertEqual(eb.balance(self.b)["spent"],1)
        (scenario.root/"gate.v").write_text("module gate; wire x; endmodule")
        self.assertEqual(scenario.execute()["status"],"blocked")

    def test_interrupted(self):
        from fpga_flow.iteration import _state_dir
        root=self.a.profile.root
        cfg=root/"fpga-project.toml"
        cfg.write_text(project_manifest_template({"project_root":str(root),"summary":{}},project_id="example"),encoding="utf8")
        e=FlowEngine.from_file(cfg)
        p=dict(mode="optimization",max_implementations=1)
        pid=sha256_json(p)[:24]
        folder=_state_dir(e)/"plans"
        folder.mkdir(parents=True,exist_ok=True)
        (folder/(pid+".json")).write_text(json.dumps(dict(p,plan_id=pid)))
        self.assertEqual(eb.brief(e,plan_id=pid)["attempt"]["status"],"planned")
        work=e.store._safe_output_path("optimization",pid)
        work.mkdir(parents=True)
        (work/"budget.json").write_text('{"left":0}')
        state=eb.brief(e,plan_id=pid)
        self.assertEqual(state["attempt"]["recorded_budget"]["left"],0)
        self.assertFalse(state["commands_launched"])
