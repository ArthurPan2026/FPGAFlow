"""Negative controls for scope, proof outcomes, and semantic delivery verification."""
import difflib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fpga_flow.comparison import decide, sensitivity, _needed
from fpga_flow.delivery_audit import _apply
from fpga_flow.fingerprint import sha256_file
from fpga_flow.optimization import _screen
from fpga_flow.proof_outcome import classify_proof, simulation_failure


def pairs(case="study", cost=253, wns=3.222):
    before = dict(lut=264,ff=160,bram=0,dsp=0,wns_ns=2.767,whs_ns=.128,wpws_ns=4.5,
                  setup_failing=0,hold_failing=0,pulse_failing=0)
    return [dict(origin=case,context="fixture",place="Default",route="Default",reference=before,
                 candidate=dict(before,lut=cost,wns_ns=wns))]


class DecisionTests(unittest.TestCase):
    goal = {"priority":["lut","wns_ns"],"minimum_gain":1,"limits":{"lut":{"max":264}}}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root/"verify").mkdir()

    def test_unresolved_equivalence_cannot_knock_out_a_competitor(self):
        engine = SimpleNamespace(profile=SimpleNamespace(root=self.root))
        plan = dict(matrix={},goal={"bindings":{"factored":{"campaign":"recipe","variant":"v"}}},
                    subjects={"factored":{"proof":{},"keys":{}}},seed=0)
        with patch("fpga_flow.optimization.load",return_value={}), \
             patch("fpga_flow.optimization._inspect",return_value=({"status":"passed"},{})), \
             patch("fpga_flow.optimization._proof",return_value={"status":"failed","step":"equivalence",
                                                             "witnesses":[],"detail":"timeout"}):
            state = _screen(engine,plan,"factored",3600,[])
        self.assertEqual(state,"incomplete")
        d = decide([dict(name="compact",status="measured",pairs=pairs()),
                    dict(name="factored",status=state,pairs=[])],self.goal)
        self.assertEqual(d["provisional_leader"],"compact")
        self.assertEqual(d["status"],"incomplete")
        self.assertIsNone(d["selected"])
        self.assertFalse(d["ranking"]["selected"])

    def test_scope_and_sensitivity(self):
        cases = [dict(name="compact",status="measured",pairs=pairs()),
                 dict(name="factored",status="measured",pairs=pairs("staged",223,3.988))]
        s = sensitivity(cases,self.goal)
        self.assertTrue(s[0]["hypothetical"])
        self.assertEqual([(p["assumed"],p["observed_policy_leader"]) for p in s[0]["cases"]][-2:],
                         [(253,"factored"), (254,"compact")])
        result = decide(cases,self.goal)
        self.assertEqual(result["status"],"incomplete")
        self.assertEqual(result["provisional_leader"],"factored")
        self.assertIsNone(result["selected"])
        self.assertFalse(result["comparison"]["common_scenarios"])
        self.assertEqual(result["comparison"]["next_comparison"]["candidate"],"compact")
        d = decide([dict(name="small",status="measured",pairs=pairs("staged")),
                    dict(name="fast",status="measured",pairs=pairs("staged",223,3.988))],self.goal)
        self.assertEqual((d["status"],d["selected"]),("passed","fast"))

    def test_shared_baseline_is_billed_once_and_old_context_cannot_be_spent(self):
        names = ["baseline", "compact", "factored"]
        plan = dict(baseline=names[0],subjects={name:{"digest":name} for name in names},
                    goal={"implementation_ceiling":0,"bindings":{
                        name:dict(campaign="study.json",variant=name) for name in names}})
        def measure(engine,campaign,variant,**kwargs):
            self.assertEqual(kwargs["mode"],"plan")
            return dict(status="planned",environment_verified=True,rtl_sha256=variant,
                        context_id="fresh",cache_hit=False,required_implementations=1)
        with patch("fpga_flow.staged.staged",side_effect=measure) as calls:
            estimate = _needed(None,plan,names[1:])
            self.assertEqual(calls.call_count,3)
            self.assertFalse(estimate["within_project_ceiling"])
            self.assertFalse(estimate["historical_evidence_credited"])
            self.assertEqual(estimate["minimum_additional_implementations"],3)
            self.assertEqual(estimate["pair_costs"],{"compact":2,"factored":2})
            self.assertEqual(estimate["authorized_implementations"],0)

    def test_conflict_and_negative_controls(self):
        for kind, expected in (("conflict","conflict"),("rejected","passed")):
            d = decide([dict(name="a",status="measured",pairs=pairs()),
                        dict(name="b",status=kind,pairs=[])],self.goal)
            self.assertEqual(d["status"],expected)
            self.assertEqual(d["selected"], "a" if kind=="rejected" else None)

    def test_counterexample_scope_and_corruption(self):
        folder = self.root/"verify"
        logfile = folder/"prove.log"
        wave = "prove/engine_0/trace.vcd"
        (folder/wave).parent.mkdir(parents=True)
        (folder/wave).write_text("$scope module test $end\n$var wire 1 ! y $end")
        logfile.write_text("basecase: Assert failed at signal\n"+wave+"\nDONE (FAIL, rc=2)")
        item = dict(step="prove",exit=2,log=logfile.name,sha256=sha256_file(logfile))
        raw = dict(path="verify",steps=[item],status="failed",step="prove",witnesses=[wave])
        state = classify_proof(self.root,raw)
        self.assertTrue(state["conclusive"])
        self.assertEqual(state["status"],"failed")
        self.assertEqual(classify_proof(self.root,dict(raw,witnesses=[]))["status"],"incomplete")
        item["exit"] = "timeout"
        self.assertEqual(classify_proof(self.root,raw)["status"],"incomplete")
        item["exit"] = 2
        logfile.write_text("changed")
        self.assertEqual(classify_proof(self.root,raw)["status"],"conflict")

    def test_simulator_crash_is_not_a_test_counterexample(self):
        p = self.root/"case"/"run"/"run0.log"
        p.parent.mkdir(parents=True)
        p.write_text("failed to load library")
        bad = dict(directory="case",status="failed",failure_kind="test",log_sha256=sha256_file(p))
        self.assertEqual(simulation_failure(self.root,bad)["status"],"incomplete")
        p.write_text("FATAL: tests/smoke.sv:22: data mismatch")
        self.assertEqual(simulation_failure(self.root,bad)["status"],"conflict")
        self.assertEqual(simulation_failure(self.root,bad|dict(log_sha256=sha256_file(p)))["status"],"failed")

    def test_offline_patch_applies_exactly(self):
        before=b"module x;\nwire a;\nendmodule"
        after=b"module x;\nwire b;\nendmodule"
        chunks = difflib.diff_bytes(difflib.unified_diff,before.splitlines(True),after.splitlines(True),
                                    b"a/dut.sv",b"b/dut.sv")
        diff = b"".join(s if s.endswith(b"\n") else s+b"\n\\ No newline at end of file\n" for s in chunks)
        self.assertEqual(_apply(before,diff,b"dut.sv"),after)
        with self.assertRaisesRegex(ValueError,"context mismatch"):
            _apply(after,diff,b"dut.sv")
        with self.assertRaisesRegex(ValueError,"patch target"):
            _apply(before,diff,b"other.sv")
