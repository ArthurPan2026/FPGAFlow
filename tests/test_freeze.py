import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from fpga_flow import execution_book as book
from fpga_flow.decision import options
from fpga_flow.iteration import IterationError
from fpga_flow.comparison import decide, brief
from fpga_flow.design_review import review
from fpga_flow.optimization import _accept
from test_decision_audit import pairs


class Policy(unittest.TestCase):
    def test_limits(self):
        goal = dict(priority=["bram"],minimum_gain=1,limits={"lut":{"max":400}},
                    allowed_increase={"lut":80})
        ref = dict(pairs()[0]["reference"],bram=4)
        opt = dict(ref,lut=344,bram=3)
        self.assertFalse(_accept(ref,opt,goal))
        goal.update(policy="bounded-tradeoff")
        self.assertTrue(_accept(ref,opt,goal))
        for change in ({"lut":345},{"pulse_failing":1},{"whs_ns":.1},{"lut":float("nan")}):
            self.assertFalse(_accept(ref,dict(opt,**change),goal))

    def test_front(self):
        goal = dict(priority=["lut"],minimum_gain=1,limits={},policy="pareto-exploration")
        rows = [dict(name="a",status="measured",pairs=pairs()),
                dict(name="b",status="measured",pairs=pairs(cost=252,wns=3))]
        result = decide(rows,goal)
        self.assertEqual(result["status"],"review-only")
        self.assertEqual(set(result["ranking"]["pareto"]),{"a","b"})
        self.assertIsNone(result["selected"])
        self.assertFalse(result["ranking"]["selected"])

    def test_stop(self):
        rows = [dict(name="a",status="measured",pairs=pairs()),
                dict(name="b",status="measured",pairs=pairs("staged",223))]
        goal = dict(priority=["lut"],minimum_gain=42,limits={})
        result = brief(decide(rows,goal),rows,dict(minimum_additional_implementations=2),goal)
        self.assertFalse(result["coverage_complete"])
        self.assertTrue(result["decision_complete"])
        self.assertEqual(set(result["failed_scenarios"]),{"a","b"})
        self.assertEqual(result["required_implementations"],0)


class Review(unittest.TestCase):
    def test_sibling_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            def project(name):
                root=Path(tmp).resolve()/name
                root.mkdir()
                engine=SimpleNamespace(profile=SimpleNamespace(root=root,state_dir=root/"state"))
                plan=dict(project_root=str(root),project_id=name,execution_key=name,
                          limits=options(dict(budget_id="workspace.lab",max_implementations=1)))
                return engine,plan
            a,pa=project("audio")
            b,pb=project("video")
            self.assertFalse(book.read(a,pa))
            state=dict(status="running",attempt_id="1",previous_attempt=None,remaining_seconds=290,
                       remaining_implementations=0)
            book.save(a,pa,state,initial=True)
            with self.assertRaises(IterationError):
                book.save(b,pb,dict(state,attempt_id="2"),initial=True)
            state.update(status="passed")
            book.save(a,pa,state)
            self.assertEqual(book.read(b,pb)["remaining_implementations"],0)
            c,pc=project("led")
            self.assertEqual(book.read(c,pc)["remaining_seconds"],290)
            with self.assertRaises(IterationError):
                book.save(c,pc,dict(state,attempt_id="3",remaining_implementations=1),initial=True)
            self.assertFalse((c.profile.state_dir/"decisions/execution.sqlite3").is_symlink())
            self.assertEqual(book.read(b,pb)["remaining_seconds"],290)
            pb["limits"]["budget_id"]="lab"
            self.assertFalse(book.read(b,pb))

    def test_width(self):
        for lo,hi,n in ((0,8192,14),(-8,7,4),(-1,0,1),(0,0,1)):
            result=review("width",dict(lower=lo,upper=hi,bits=n,signed=lo<0))
            self.assertEqual(result["minimum_bits"],n)
            self.assertEqual(result["status"],"passed")
        self.assertEqual(review("width",dict(lower=0,upper=16384,bits=14))["wrapped"],0)

    def test_budget(self):
        for limit in range(4):
            r=review("budget",dict(spent=0,reserved=0,ceiling=limit,
                       experiments={"a":["base","A"],"b":["base","B"]}))
            self.assertEqual(r["needed"],3)
            self.assertEqual(r["shortfall"],3-limit)
            self.assertFalse(r["execution_authorized"])

    def test_packing(self):
        text="| Slice | 76 |\n| SLICEM | 33 |\n| SLICEL | 43 |"
        self.assertTrue(review("packing",dict(report=text))["packing"]["slice_counts_match"])
        self.assertEqual(review("packing",dict(report=""))["status"],"incomplete")

    def test_stream(self):
        a=dict(valid=True,ready=True,payload="Cb:11")
        b=dict(a,payload="Cr:23")
        idle=dict(a,valid=False)
        def run(trace):
            return review("stream",dict(reference=[a,b],candidate=trace,max_delay=1))
        self.assertEqual(run([dict(a,ready=False),a,b])["status"],"passed")
        self.assertEqual(run([idle,b,a])["transaction"],0)
        self.assertEqual(run([dict(a,ready=False),b,a])["reason"],"unstable-under-backpressure")
        self.assertEqual(run([a])["status"],"incomplete")
        self.assertEqual(run([a,idle,idle])["reason"],"missing")
        self.assertEqual(run([a,idle,idle,b])["reason"],"latency")
