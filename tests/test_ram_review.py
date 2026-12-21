import unittest

from fpga_flow.design_review import review


class RamReview(unittest.TestCase):
    def run_trace(self, result="11", consume=True, policy="forward", delay=1, **kwargs):
        samples=[dict(cycle=17,read=0,write=0,din="11",dout="00",consume=False),
                 dict(cycle=18,read=1,write=None,din="00",dout=result,consume=consume)]
        samples[0].update(kwargs)
        return review("memory",dict(width=2,latency=delay,samples=samples,policy=policy))

    def test_alignment(self):
        self.assertEqual(self.run_trace()["status"],"passed")
        self.assertEqual(self.run_trace("01")["status"],"failed")
        self.assertEqual(self.run_trace(policy="forbid")["status"],"failed")
        self.assertEqual(self.run_trace(policy="observe")["status"],"report-only")
        self.assertEqual(self.run_trace("xz")["first_issue"]["consume"],18)
        self.assertEqual(self.run_trace("xx")["status"],"incomplete")

    def test_no_vacuous_forward(self):
        for change in (dict(consume=False),dict(read=None),dict(write=1),dict(delay=2),dict(din="1x")):
            with self.subTest(change=change):
                self.assertEqual(self.run_trace(**change)["status"],"incomplete")
        self.assertEqual(self.run_trace(consume=False)["counts"]["unused"],1)
        self.assertEqual(self.run_trace(delay=2)["counts"]["pending"],1)

    def test_bad_inputs(self):
        for change in (dict(cycle=1),dict(din="2x"),dict(delay=0),dict(policy="guess"),
                       dict(write=True),dict(read=-1),dict(consume=1),dict(result="1")):
            with self.assertRaises(ValueError):
                self.run_trace(**change)
