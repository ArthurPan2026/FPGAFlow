"""Offline transfer learning, measured-vs-synthetic separation and hard policy vetoes."""
from copy import deepcopy
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow.transfer import rank_candidates, transfer


class TestRanking(unittest.TestCase):
    objectives = {"lut":"minimize","wns_ns":"maximize"}
    limits = {"wns_ns":{"min":0}}

    @staticmethod
    def candidate(uid, lut, wns, cost=1, status="passed"):
        return {"id":uid, "metrics":{"lut":lut, "wns_ns":wns}, "status":status, "cost_seconds":cost}

    def test_pareto_order_and_limits(self):
        a = self.candidate
        rows = [a("cheap-bad",1,-1,0),a("small",10,1,2),a("fast",20,3,4),
                a("dominated",20,2,1),a("unknown",None,4),a("conflict",4,6,0,"conflict")]
        result = rank_candidates(rows,self.objectives,self.limits,priority=["wns_ns"],
                                 max_seconds=4,max_attempts=2)
        self.assertEqual(result["pareto"],["fast","small"])
        self.assertEqual(result["selected"],["fast"])
        self.assertEqual(result["reserved_seconds"],4)
        self.assertEqual(set(result["rejected"]),{"unknown","cheap-bad","conflict"})
        self.assertEqual(result["deferred"],{"small":"remaining-cost-budget"})
        self.assertEqual(rank_candidates(rows,self.objectives,self.limits,max_attempts=1)["selected"],["small"])

    def test_budget_and_numeric_safety(self):
        a = self.candidate
        rows = [a("a",1,1,.1),a("b",2,2,.2)]
        self.assertEqual(rank_candidates(rows,self.objectives,max_seconds=.3)["reserved_seconds"],.3)
        self.assertFalse(rank_candidates(rows,self.objectives,max_attempts=0)["selected"])
        for kw in ({"max_attempts":-1},{"max_attempts":True},{"priority":["bad"]},
                   {"limits":{"lut":{"min":2,"max":1}}},{"max_seconds":float("nan")}):
            with self.assertRaises(ValueError):
                rank_candidates(rows,self.objectives,**kw)
        for cost in [float("nan"),float("inf"),None,-1,True]:
            self.assertFalse(rank_candidates([a("bad",1,1,cost)],self.objectives,max_seconds=5)["selected"])
        with self.assertRaises(ValueError):
            rank_candidates(rows+rows,self.objectives)


@unittest.skipUnless(find_spec("jsonschema"), "transfer schema validation")
class TestTransfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.engine = SimpleNamespace(profile=SimpleNamespace(root=self.root))
        self.data = json.loads((Path(__file__).resolve().parents[1]/"examples/transfer.json").read_text())
        guard = patch("subprocess.Popen",side_effect=AssertionError("unexpected process"))
        guard.start()
        self.addCleanup(guard.stop)

    def call(self,mode="recommend"):
        (self.root/"transfer.json").write_text(json.dumps(self.data))
        return transfer(self.engine,mode=mode)

    def test_read_only_validation_does_not_load_sampler(self):
        from fpga_flow.exploration import suggest
        import sys
        row=dict(design="x",status="passed",params={"n":1},metrics={"lut":4})
        example=dict(design="x",space={"n":[1,2]},objectives={"lut":"minimize"},budget=2,trials=[row])
        with patch.dict(sys.modules,{"optuna":None}):
            self.assertEqual(suggest(example,evidence_only=True)["accepted"],1)
            row["params"]["n"]=9
            with self.assertRaisesRegex(ValueError,"outside"):
                suggest(example,evidence_only=True)

    def test_review_and_backtest(self):
        r = self.call()
        self.assertEqual(r["source"],"synthetic")
        self.assertFalse(r["commands_launched"] or r["signoff"])
        self.assertEqual(r["ranking"]["selected"],["safe"])
        self.assertEqual(r["predictions"]["safe"]["support_designs"],6)
        self.assertFalse(r["predictions"]["safe"]["confidence"]["prediction_guarantee"])
        self.assertEqual(r["predictions"]["unseen"]["status"],"unknown")
        self.assertEqual(r["predictions"]["incomplete"]["blocked"],"verification-unknown")
        back = self.call("backtest")["backtest"]
        self.assertEqual((back["rows_scored"],back["designs_scored"]), (3,3))
        self.assertEqual(back["abstained"],{"insufficient-independent-designs":3})
        self.assertIn("mae",back["metrics"]["lut"])

    def test_recent_underestimate_and_cold_start(self):
        data=self.call()
        window=data["predictions"]["safe"]["validation"]
        self.assertEqual(window["holdouts"],3)
        self.assertEqual(window["underestimate_guard_seconds"],1)
        self.assertEqual(data["ranking"]["reserved_seconds"],18)
        self.data["budget"]["seconds"]=17
        self.assertFalse(self.call()["ranking"]["selected"])
        self.data["observations"].pop()
        self.assertEqual(self.call()["predictions"]["safe"]["blocked"],"insufficient-earlier-holdouts")

    def test_drift_abstains_and_future_data_do_not_rescue(self):
        for i in (3,4,5):
            row=self.data["observations"][i]
            # Old neighbouring gains no longer generalize, even though the median is positive.
            row["metrics"]["lut"]=row["features"]["baseline"]["lut"]
        result=self.call()["predictions"]["safe"]
        self.assertIn("lut",result["validation"]["worse_than_unchanged"])
        self.assertEqual(result["blocked"],"recent-transfer-regression")
        extra=deepcopy(self.data["observations"][1])
        extra.update(id="late",observed_at=1000,decision_at=999,cost_seconds=100)
        extra["features"]["design"]="later"
        self.data["observations"].append(extra)
        self.assertEqual(self.call()["predictions"]["safe"]["validation"],result["validation"])

    def test_no_future_or_design_leakage(self):
        rows = self.data["observations"]
        rows[0]["features"]["design"] = "target"
        self.data["target"]["as_of"] = rows[3]["observed_at"]
        prediction = self.call()["predictions"]["safe"]
        self.assertEqual(prediction["support_designs"],2)
        self.assertEqual(prediction["excluded"],{"same-design":1,"not-earlier":3})
        self.assertIsNone(prediction["predicted_metrics"])
        for row in rows:
            row["features"]["design"] = "same"
        self.assertEqual(self.call("backtest")["backtest"]["rows_scored"],0)
        for row in rows:
            row["decision_at"] = None
        self.assertEqual(self.call("backtest")["backtest"]["abstained"],{"unverified-decision-time":6})

    def test_duplicate_design_does_not_dominate(self):
        first = self.data["observations"][0]
        before = self.call()["predictions"]["safe"]
        self.data["observations"].extend(dict(first,id=f"copy-{i}") for i in range(20))
        after = self.call()["predictions"]["safe"]
        self.assertEqual(after["observations"],26)
        for key in ("support_designs","gain","predicted_cost_seconds","confidence"):
            self.assertEqual(before[key],after[key])

    def test_constraints_veto_low_cost_and_block_spending(self):
        self.data["budget"]["seconds"] = 12
        self.assertFalse(self.call()["ranking"]["selected"])
        self.data["budget"]["seconds"] = 200
        self.data["limits"]["wns_ns"]["min"] = .36
        r = self.call()
        self.assertFalse(r["ranking"]["selected"])
        self.assertIn("limit:wns_ns",r["predictions"]["safe"]["blocked"])

    def test_no_transfers_across_tool_device_scope_or_structure(self):
        for key in ("tool","part","structure","scope","clock_ns"):
            f = self.data["target"]["features"]
            original = f[key]
            f[key] = {"clock_ns":1000,"scope":"system"}.get(key,"other")
            self.assertEqual(self.call()["predictions"]["safe"]["support_designs"],0)
            f[key] = original

    def test_library_digest_and_mixed_sources(self):
        library = self.call("export")["library"]
        f = self.root/"observations.json"
        f.write_text(json.dumps(library))
        self.data["libraries"] = [{"path":f.name,"sha256":sha256(f.read_bytes()).hexdigest()}]
        self.assertEqual(self.call()["records"],6)
        self.data["source"] = "measured"
        with self.assertRaisesRegex(ValueError,"mix"):
            self.call()
        f.write_text("{}")
        with self.assertRaisesRegex(ValueError,"digest"):
            self.call()

    def test_conflicting_ids_and_bad_time(self):
        duplicate = deepcopy(self.data["observations"][0])
        duplicate["cost_seconds"] += 1
        self.data["observations"].append(duplicate)
        with self.assertRaisesRegex(ValueError,"Conflicting"):
            self.call()
        duplicate["decision_at"] = duplicate["observed_at"]
        with self.assertRaisesRegex(ValueError,"follow"):
            self.call()
