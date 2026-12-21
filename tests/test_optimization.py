"""Negative controls for local optimization and a portable, hash-bound delivery."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from fpga_flow.fingerprint import sha256_file
from fpga_flow.optimization import (_accept, _current, _deliver, _rank, _staged_pair,
                                    check_bundle, outcome)
from fpga_flow.knowledge import query


class OptimizationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.engine = SimpleNamespace(profile=SimpleNamespace(root=self.root))
        self.goal = dict(priority=["lut","wns_ns"], minimum_gain=1, limits={"ff":{"max":30}})
        self.baseline = dict(lut=80,ff=20,dsp=0,bram=2,wns_ns=.2,whs_ns=.1,wpws_ns=.5,
                             setup_failing=0,hold_failing=0,pulse_failing=0)

    def test_non_regression_is_a_hard_gate(self):
        base = self.baseline
        self.assertTrue(_accept(base, dict(base,lut=79), self.goal))
        for k,v in dict(ff=21,dsp=1,bram=3,wns_ns=.1,whs_ns=.09,wpws_ns=-.1,
                        setup_failing=1,hold_failing=1,pulse_failing=1,lut=80).items():
            with self.subTest(metric=k):
                self.assertFalse(_accept(base,dict(base,lut=70)|{k:v},self.goal))
        self.assertFalse(_accept(base,dict(base,lut=float("nan")),self.goal))
        self.assertFalse(_accept(base,dict(base,lut=10),dict(self.goal,limits={"ff":{"max":19}})))

    def test_worst_of_matches_and_priority(self):
        def paired(gains):
            return [dict(reference=self.baseline,candidate=dict(self.baseline,lut=80-gain)) for gain in gains]
        rows = [{"name":k,"status":"measured","pairs":paired(v)}
                for k,v in {"p":[10,4],"q":[8,5],"r":[30,-1]}.items()]
        ranking = _rank(rows,self.goal)
        self.assertEqual(outcome(rows,ranking),("passed","q"))
        self.assertEqual(rows[0]["worst_gain"]["lut"],4)
        self.assertEqual(rows[2]["status"],"retained-baseline")
        self.assertTrue("r" not in ranking["ranked"])
        for missing in ("incomplete","unbound","blocked","missing-measurement"):
            self.assertEqual(outcome([*rows,{"status":missing}],ranking),("incomplete",None))
        self.assertEqual(outcome([*rows,{"status":"conflict"}],ranking),("conflict",None))
        self.assertEqual(outcome([rows[2]],{"ranked":[]}),("no-improvement",None))

    def test_no_partial_pair_when_budget_is_insufficient(self):
        import time
        plan = dict(baseline="base",goal=dict(bindings={k:dict(campaign="x",variant=k) for k in ("base","new")}))
        with patch("fpga_flow.staged.staged",return_value={"status":"planned","cache_hit":False}) as call:
            pairs = _staged_pair(self.engine,plan,"new",{"left":1},time.monotonic()+60,
                                 lambda _:self.fail("spent budget"))
            self.assertFalse(pairs)
            self.assertEqual([c.kwargs["mode"] for c in call.call_args_list],["plan","plan"])

    def test_new_conflict_overrides_archived_result(self):
        with patch("fpga_flow.optimization.eligibility",return_value={"status":"conflict"}):
            plan = {"subjects":{"x":{"keys":{"mock":{"run":"run1"}}}}}
            self.assertEqual(_current(self.engine,plan,{"status":"passed"}),"conflict")
        self.assertEqual(query("show","BUILD-013")["item"]["stage"],"verification")

    def test_bundle_is_offline_and_never_writes_the_source(self):
        plan={"subjects":{}, "baseline":"base","plan_id":"0"*24}
        for label in ("base","candidate"):
            path = self.root / (label+".sv")
            path.write_text(f"module {label}; endmodule\n")
            plan["subjects"][label] = dict(path=path.name,digest=sha256_file(path))
        bundle=self.root/"delivered"
        original=(self.root/"base.sv").read_bytes()
        receipt=_deliver(self.engine,bundle,plan,{"selected":"candidate"}, {"checks":["test"]})
        self.assertEqual(original,(self.root/"base.sv").read_bytes())
        self.assertIn(b"+module candidate", (bundle/"proposal.patch").read_bytes())
        self.assertFalse(check_bundle(bundle,receipt)["signoff"])
        with self.assertRaises(ValueError):
            check_bundle(bundle,"0"*64)
        (bundle/"extra").write_text("unexpected")
        with self.assertRaises(ValueError):
            check_bundle(bundle,receipt)
        (bundle/"extra").unlink()
        (bundle/"proposed.sv").write_text("changed")
        with self.assertRaises(ValueError):
            check_bundle(bundle,receipt)
