"""Candidate review is conservative even when individual tools report success."""
from __future__ import annotations

from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow.candidate import _controls, _decision, _inspect, _paired_trials, _unsigned_products, review
from fpga_flow.fingerprint import sha256_file
from fpga_flow.study_review import _policy, _primitive_profile


def config(path="a.sv"):
    return {"suite":"test","manifest":"simulation.json","contract":"suite","design_id":path,
            "spec":{"design_sources":[path],"sources":[path,"tb.sv"],"top":"tb",
                    "trace":{"version":2,"fields":["stimulus","data"]},"backends":["sim"]},
            "subject_sources":{path:"sig"}, "sources":{path:"sig","tb.sv":"tb"},
            "vectors":{}, "vendor":False, "languages":["sv"],"providers":{"sim":{"blocked":[]}}}


class CandidateTests(unittest.TestCase):
    def test_paired_controls(self):
        reference = _controls(config())
        self.assertEqual(reference, _controls(config("b.sv")))
        for what in ("sources", "vectors", "spec"):
            new = config("b.sv")
            new[what]["tb.sv" if what == "sources" else "added"] = "modified"
            self.assertNotEqual(reference, _controls(new))
        for key in ("design_sources","trace"):
            new = config()
            new["spec"].pop(key)
            with self.assertRaises(ValueError):
                _controls(new)

    def test_unsigned_hypothesis(self):
        text = "module d; wire [2:0] x; wire [3:0] y; wire [6:0] result = x * (y + 5'd1); endmodule"
        hint, = _unsigned_products(text)
        self.assertEqual(hint["range"],[0,112])
        self.assertEqual(hint["minimum_result_bits"],7)
        self.assertIsNone(hint["savings"])
        self.assertFalse(hint["automatically_applied"])
        for x in range(8):
            for y in range(16):
                self.assertEqual(x*(y+1),x*y+x)
        for bad in (text.replace("wire [2","wire signed [2"),text.replace("[6:","[5:"),
                    text.replace("5'd1","4'd1"),text+text):
            self.assertEqual(_unsigned_products(bad),[])

    @patch("fpga_flow.candidate._opportunities",return_value=[])
    def test_subject_and_conflict(self, _):
        e = SimpleNamespace(profile=SimpleNamespace(root=Path.cwd()))
        uid = "uid"
        with patch("fpga_flow.candidate.identities",return_value={"run":"key"}), \
             patch("fpga_flow.candidate.eligibility") as state, patch("fpga_flow.candidate.fetch") as fetch:
            state.return_value = {"status":"conflict"}
            result, rows = _inspect(e, config(), 17)
            self.assertEqual(result["status"],"conflict")
            self.assertFalse(rows)
            fetch.assert_not_called()
            state.return_value = {"status":"eligible", "pass_id":uid}
            fetch.return_value = {"id":uid,"design_id":"different","status":"passed"}
            result, rows = _inspect(e, config(), 17)
            self.assertEqual(result["status"],"incomplete")
            self.assertFalse(rows)
            self.assertEqual(result["evidence"]["sim"]["status"],"identity-mismatch")

    def test_policy_and_similarity(self):
        trials = [{"metrics":{"lut":v,"seconds":i+1},"params":{"variant":k},"status":"passed"}
                  for i,(v,k) in enumerate(zip([2,2,1,1,1,2],"aabbba"))]
        config = {"objectives":["lut"],"variants":["a","b"]}
        data = {"accepted":6, "status":"budget-exhausted", "trials":trials}
        result = _policy(data,config,2,4)
        self.assertEqual(result["early_stop"]["first_stop_after"],5)
        self.assertEqual(result["early_stop"]["subsequent_historical_seconds"],6)
        self.assertFalse(result["early_stop"]["physical_equivalence_proven"])
        self.assertEqual(result["status"],"budget-exhausted")
        self.assertIsNone(_policy(data,config,0,4)["early_stop"]["first_stop_after"])
        head = "| Ref Name | Used | Functional Category |"
        item = "| LUT6 | 34 | LUT |"
        self.assertEqual(_primitive_profile([head, item]),{"LUT6":34})
        self.assertIsNone(_primitive_profile([head,item,item]))
        self.assertIsNone(_primitive_profile([item]))

    def test_matched_directives_and_signed_gain(self):
        metrics = dict(lut=10, ff=10, dsp=0, bram=0, wns_ns=1, whs_ns=1, wpws_ns=1, seconds=2)
        config1 = {"variants":{"a":"a.sv","b":"b.sv"},"reference":"a.sv"}
        rows = [{"params":{"variant":k,"place":"Default","route":"Explore"},
                 "metrics":dict(metrics,lut=v), "status":"passed", "work":"abc"}
                 for k,v in (("a",10),("b",8))]
        signatures = [{"params":t["params"],"rtl_sha256":"sig"} for t in rows]
        data = {"trials":rows,"design":"D","proof_steps":{"a":[], "b":[]},
                "similarity":{"signatures":signatures}}
        def report():
            return _paired_trials(data,config1,config(),config("b.sv"))
        pairs = [{"status":"passed"}]
        self.assertEqual(_decision("passed","passed",pairs,report()),"local-improvement")
        self.assertEqual(_decision("passed","passed",[{"status":"failed"}],report()),"rejected")
        self.assertEqual(_decision("passed","failed",[],report()),"rejected")
        self.assertEqual(_decision("incomplete","passed",pairs,report()),"blocked")
        self.assertEqual(_decision("passed","incomplete",pairs,report()),"incomplete")
        rows[1]["metrics"]["whs_ns"] -= .1
        self.assertEqual(_decision("passed","passed",pairs,report()),"tradeoff")
        rows[1]["params"]["place"] = "Explore"
        self.assertEqual(report()["status"],"no-matched-directives")
        signatures[1]["rtl_sha256"] = "no"
        with self.assertRaisesRegex(ValueError, "different RTL"):
            report()

    @unittest.skipUnless(find_spec("jsonschema"), "simulation extra")
    def test_memory_advice_is_not_release_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root/"example.vhd"
            src.write_text("""architecture rtl of top is begin
                fifo: entity mem.dual generic map (DATA_WIDTH => 3, ADDR_WIDTH => 8)
                   port map (clk => clk100, we_b => '0');
                end rtl;""")
            cp = root/"existing.dcp"
            cp.write_bytes(b"fixture")
            spec = {"version":1,"kind":"memory","name":"width","instance":"fifo","source":src.name,
                    "inputs":{src.name:sha256_file(src)},"checkpoint":cp.name,
                    "checkpoint_sha256":sha256_file(cp),"port_bindings":{"clk":"clk100","we_b":"'0'"},
                    "tile_equivalent":.5,"physical_bits":18432,"proposed_mapping":"SDP",
                    "obligations":["read collision"]}
            manifest = root/"candidates.json"
            manifest.write_text(json.dumps(spec))
            e = SimpleNamespace(profile=SimpleNamespace(root=root))
            with patch("subprocess.Popen",side_effect=AssertionError("no external tools")):
                result = review(e)
                row = result["candidates"][0]
                self.assertEqual(row["status"],"blocked")
                self.assertEqual(row["fill_percent"],4.17)
                self.assertIsNone(row["recoverable_tiles"])
                self.assertFalse(result["signoff"])
                self.assertFalse(result["commands_launched"])
                cp.write_bytes(b"other")
                self.assertEqual(review(e)["candidates"][0]["changed_or_missing"],[cp.name])
                with self.assertRaisesRegex(ValueError,"Unknown candidate"):
                    review(e,name="absent")
                manifest.write_text(json.dumps(spec | {"script":"bad"}))
                with self.assertRaisesRegex(ValueError,"Candidate manifest"):
                    review(e)
