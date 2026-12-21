import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow import knowledge
from fpga_flow.impl_history import history, summarize_ledger
from fpga_flow.proof import prove
from fpga_flow.rtl_link import _arrays, _capacity, _link, integer, scan
from fpga_flow.study import _read_trials, metrics


class LabTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()

    def test_integer_subset(self):
        self.assertEqual(integer("WIDTH * (1 << ADDR)", {"WIDTH": 16, "ADDR": 8}), 4096)
        self.assertEqual(integer("integer(ceil(log2(real(SIZE))))", {"SIZE": 1025}), 11)
        for unsafe in ("abs(1)", "1/0", "3/2", "2**9999", "2**31", "unknown", "1<<-1", "__import__('os')"):
            self.assertIsNone(integer(unsafe, {}))

    def test_mixed_language_generate_and_unknown(self):
        sv = """module top;
          localparam int N = 3*4;
          // mem fake ();
          mem #(.WIDTH(N)) shared ();
          endmodule"""
        vh = """architecture rtl of mem is begin
          x : xpm_memory_tdpram generic map (MEMORY_SIZE => WIDTH * (2 ** 4)) port map (clk => clk);
          end rtl;"""
        units = [*scan("a.sv", sv), *scan("b.vhd", vh)]
        links, ambiguous = _link(units, {"shared", "shared/g[2].x", "fake", "notshared"})
        self.assertFalse(ambiguous)
        self.assertEqual(links["shared/g[2].x"]["params"]["MEMORY_SIZE"], 192)
        self.assertNotIn("fake", links)
        self.assertNotIn("notshared", links)
        self.assertEqual(links["shared"]["definition"]["file"], "b.vhd")
        cells = [{"name":"shared/g[2].x/base/ram", "ports":None, "region":"X0Y1", "tile_equivalent":.5}]
        result = _capacity(cells, links)[0]
        self.assertEqual(result["raw_gap_bits"], 18432-192)
        self.assertIsNone(result["recoverable_tiles"])
        self.assertIsNone(_capacity(cells, {})[0]["fill_percent"])
        links["shared/g[2].x"]["params"]["MEMORY_SIZE"] = 99999
        self.assertEqual(_capacity(cells, links)[0]["status"], "inconsistent")

    def test_ambiguous(self):
        units = list(scan("x.v", "module a; mem i(); endmodule\nmodule b; mem i(); endmodule"))
        links, ambiguous = _link(units, {"i"})
        self.assertFalse(links)
        self.assertIn("i", ambiguous)

    def test_wrapper_label_is_not_global(self):
        units = list(scan("video.v", "module v; video_impl inst(); other shared(); endmodule"))
        links, ambiguous = _link(units, {"a/inst", "b/shared", "c/shared"})
        self.assertEqual(ambiguous, {"a/inst", "b/shared", "c/shared"})
        self.assertFalse(links)

    def test_array(self):
        declarations = _arrays({"unit.vhd": """architecture rtl of foo is
        type words is array (natural range <>) of std_logic_vector(7 downto 0);
        signal mem : words(0 to 255);
        attribute ram_style of mem : signal is "block";
        begin end;"""})
        self.assertEqual(declarations["foo", "mem"][0]["depth"], 256)

    def test_history_and_mixed_runs(self):
        rows = [{"mode": mode, "status": state, "elapsed_seconds": time} for mode, state, time in (
            ("incremental", "succeeded", 80), ("incremental", "failed", 30),
            ("clean", "succeeded", 100), ("incremental_then_clean", "succeeded", 350))]
        summary = summarize_ledger(rows, 2)
        self.assertEqual(summary["hypothetical_retry"]["success_fraction_must_exceed"], .6)
        self.assertEqual(summarize_ledger(rows[1:], 1)["hypothetical_retry"]["status"],
                         "insufficient-separate-observations")
        self.assertFalse(summary["automatic_retry"])

    def test_import_is_idempotent(self):
        record = {"run_id":"token", "stage":"hardware", "target":"test", "status":"succeeded"}
        store = SimpleNamespace(_safe_output_path=lambda *s: self.root.joinpath(*s),
                               list_runs=lambda **kw:[record, dict(record, cache_hit=True)])
        engine = SimpleNamespace(profile=SimpleNamespace(root=self.root, stages={"hardware":True}),
                                 store=store, _target=lambda *_:"test")
        self.assertFalse(history(engine, "hardware")["database_present"])
        with patch("fpga_flow.impl_history._log_details", return_value={"mode":"unknown"}):
            self.assertEqual(history(engine, "hardware", refresh=True)["imported"], 1)
            self.assertEqual(history(engine, "hardware", refresh=True)["imported"], 0)
            record["status"] = "failed"
            with self.assertRaises(ValueError):
                history(engine, "hardware", refresh=True)
        self.assertEqual(history(engine, "hardware")["records"], 1)

    def test_interruption_and_route_validation(self):
        (self.root/"attempt-0001.json").write_text(json.dumps({"design":"d", "status":"pending"}))
        with self.assertRaisesRegex(ValueError, "interrupted"):
            _read_trials(self.root, self.root, "d")
        (self.root/"routing.rpt").write_text("# of routable nets... : 3\n# of fully routed nets... : 2\n"
                                             "# of nets with routing errors... : 0")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            metrics(self.root)

    def test_guidance(self):
        self.assertEqual(knowledge.query("show", "FORMAL-003")["origin"], "bundled")

    @unittest.skipUnless(all(shutil.which(x) for x in ("sby","eqy","bitwuzla","yosys","yosys-smtbmc")), "formal tools")
    def test_proof_and_negative_controls(self):
        cfg = {"top":"dut", "reference":"reference.v", "properties":"contract.sv", "variants":{"v":"gate.v"}}
        reference = "module dut(input x, output y, output z); assign y=x; assign z=~x; endmodule"
        (self.root/"reference.v").write_text(reference)
        (self.root/"contract.sv").write_text("""module contract;
            (* anyseq *) reg x;
            wire y,z;
            dut d(x,y,z);
            always @* begin assert(y == x); cover(y); end
        endmodule""")
        def check(text):
            (self.root/"gate.v").write_text(text)
            return prove(self.root, self.root, cfg, "v")
        self.assertEqual(check(reference)["status"], "passed")
        self.assertTrue(check(reference)["cache_hit"])
        self.assertEqual(check(reference.replace("y=x", "y=~x"))["step"], "prove")
        self.assertEqual(check(reference.replace("z=~x", "z=x"))["step"], "equivalence")
        (self.root/"contract.sv").write_text((self.root/"contract.sv").read_text().replace("cover(y)", "cover(y && !x)"))
        self.assertEqual(check(reference)["step"], "cover")
