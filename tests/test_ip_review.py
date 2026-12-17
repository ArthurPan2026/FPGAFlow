from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fpga_flow.ip_review import review


_BASIC = """
[[clocks]]
name = "a"
constraint = "external"
frequency_hz = 100000000

[[resets]]
name = "arst_n"
clock = "a"
active = "low"
release = "sync"

[[requirements]]
id = "REQ-001"
tests = ["functional", "host"]
"""

_CLOCK_B = """
[[clocks]]
name = "b"
constraint = "generated"
frequency_hz = 100000000
may_stop = true

[[resets]]
name = "arst_n"
clock = "b"
active = "low"
release = "sync"
"""

_RELATION = """
[[clock_relations]]
from = "a"
to = "b"
relationship = "asynchronous"
"""

_FIFO = """
[[crossings]]
id = "audio"
source_clock = "a"
destination_clock = "b"
kind = "stream"
implementation = "async_fifo"
buffer = "pcm"
loss_allowed = false

[[buffers]]
name = "pcm"
depth = 512
initial_fill = 256
width_bits = 48
input_rate_hz = 48000
output_rate_hz = 48000
relative_drift_ppm = 100
backpressure = false
rate_matching = "none"
"""


class ContractReview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.root.mkdir()
        self.path = self.root / "design.toml"
        self.manifest = {
            "ip": {"contracts": {"design": "design.toml"}},
            "workflow": {
                "suites": {"functional": ["sim", "host"]},
                "stages": {"sim": {"kind": "test"}, "host": {"kind": "validate"},
                           "hardware": {"kind": "build"}},
            },
        }

    def check(self, value, status="pass", code=None):
        self.path.write_text(value, encoding="utf-8")
        result = review(self.root, self.manifest)
        self.assertEqual(status, result["status"], result)
        if code:
            self.assertIn(code, {x["code"] for x in result["findings"]}, result)
        json.dumps(result, allow_nan=False)
        return result

    def test_disabled_and_legacy_do_not_infer_hardware(self):
        for manifest in ({}, {"ip": {"enabled": False}}):
            self.assertEqual("not_configured", review(self.root, manifest)["status"])
        self.assertEqual("blocked", review(self.root, {"ip": []})["status"])

    def test_combinational_needs_no_reset_or_cdc(self):
        self.manifest["ip"]["features"] = {"combinational": True}
        basic = self.check(_BASIC[_BASIC.index("[[requirements]]"):])
        self.assertEqual([], basic["findings"])
        self.assertEqual(0, basic["clock_count"])
        self.check(_BASIC, "blocked", "clock.conflict")

    def test_cross_file_hash_and_resolve_only_real_tests(self):
        extra = self.root / "extra.toml"
        extra.write_bytes(_CLOCK_B.encode())
        self.manifest["ip"]["contracts"]["extra"] = "extra.toml"
        result = self.check(_BASIC)
        self.assertEqual("declarations_only", result["scope"])
        self.assertEqual(2, result["clock_count"])
        self.assertEqual(sha256(extra.read_bytes()).hexdigest(), result["contracts"]["extra.toml"])
        self.assertEqual(["sim", "host"], result["requirements"][0]["stages"])
        for replacement in ("missing", "hardware"):
            self.check(_BASIC.replace("functional", replacement), "blocked", "requirements.invalid")
        self.check(_BASIC + _CLOCK_B, "blocked", "clocks.invalid")

    def test_invalid_path_and_shapes(self):
        (self.root.parent / "outside.toml").write_bytes(_BASIC.encode())
        for path in ("../outside.toml", "..\\outside.toml", "Z:outside.toml",
                     "missing.toml", "design.toml:other.toml", str(self.path.resolve()), 42):
            self.manifest["ip"]["contracts"]["design"] = path
            self.check(_BASIC, "blocked", "contract.read")
        self.manifest["ip"]["contracts"]["design"] = "design.toml"
        for text in ("[clocks]", "[[clockz]]", "[[", "schema_version = true", "clocks=[1]"):
            self.check(text, "blocked")
        self.check(_BASIC.replace("100000000", "true"), "blocked", "clocks.invalid")
        self.check(_BASIC.replace("100000000", "nan"), "blocked", "clocks.invalid")
        self.check(_BASIC.replace("100000000", "inf"), "blocked", "clocks.invalid")

    def test_linked_contract_rejected(self):
        try:
            (self.root / "link.toml").symlink_to(self.path)
        except OSError as exc:
            self.skipTest(str(exc))
        self.manifest["ip"]["contracts"]["design"] = "link.toml"
        self.check(_BASIC, "blocked", "contract.read")

    def test_declared_clock_constraint_exists_and_is_hashed(self):
        design = _BASIC.replace("external", "local.xdc")
        self.check(design, "blocked", "clocks.invalid")
        xdc = self.root / "local.xdc"
        xdc.write_bytes(b"create_clock -period 10 [get_ports a]")
        self.assertEqual({"local.xdc": sha256(xdc.read_bytes()).hexdigest()}, self.check(design)["constraints"])

    def test_reset_polarity_and_unknown_domain(self):
        tied = _BASIC.replace('active = "low"', 'active = "low"\ntied_level = 0')
        self.check(tied, "blocked", "reset.held")
        self.check(tied.replace("level = 0", "level = 1"))
        self.check(_BASIC.replace('clock = "a"', 'clock = "unknown"'), "blocked", "resets.invalid")

    def test_declarations_dont_assume_equal_rates_are_synchronous(self):
        crossing = """
[[crossings]]
id = "cfg"
kind = "coherent_bus"
implementation = "handshake"
source_clock = "a"
destination_clock = "b"
"""
        self.check(_BASIC + _CLOCK_B + crossing, code="cdc.relation")
        design = _BASIC + _CLOCK_B + _RELATION + crossing
        result = self.check(design, code="cdc.stop")
        self.assertEqual("asynchronous", result["analyses"]["crossings"][0]["relationship"])
        self.check(design.replace("handshake", "sync"), "blocked", "cdc.coherence")
        self.check(design.replace("coherent_bus", "event").replace("handshake", "pulse"),
                   "blocked", "cdc.event")
        self.check(design + _RELATION, "blocked", "clock_relations.invalid")

    def test_frame_configuration_and_same_cycle_buffer_retirement(self):
        self.manifest["ip"]["features"] = {"runtime_configuration": True}
        tx = """
[[transactions]]
name = "packet"
accepted_on = "snapshot"
completed_on = "island_commit"
reset_behavior = "cancel"
"""
        self.check(_BASIC + tx, "blocked", "transactions.invalid")
        tx += 'configuration_bound_on = "input_sof"\naccept_during_retire = true\nretire_scope = "entire_queue"\n'
        self.check(_BASIC + tx, "blocked", "transaction.same_cycle_loss")
        self.check(_BASIC + tx.replace("entire_queue", "committed_only"))
        self.check(_BASIC + tx + "loss_allowed = true")

    def test_async_fifo_drift_goes_both_directions(self):
        design = _BASIC + _CLOCK_B + _RELATION + _FIFO
        result = self.check(design, "blocked", "cdc.lossless")
        data = result["analyses"]["buffers"][0]
        for key in ("unregulated_full_seconds", "unregulated_empty_seconds"):
            self.assertAlmostEqual(256 / 4.8, data[key])
        self.check(design.replace('matching = "none"', 'matching = "backpressure"'), "blocked", "buffers.invalid")
        regulated = design.replace('matching = "none"', 'matching = "backpressure"').replace("backpressure = false", "backpressure = true")
        self.check(regulated + "continuous_output = true", code="fifo.drain")
        self.check(design.replace("loss_allowed = false", "loss_allowed = true"), code="fifo.drift")
        self.check(design.replace("fill = 256", "fill = 513"), "blocked", "buffers.invalid")
        self.check(design.replace('buffer = "pcm"', 'buffer = "unknown"'), "blocked", "crossings.invalid")

    def test_counter_wrap_boundary_and_historical_truncation(self):
        design = _BASIC + """
[[counters]]
name = "cycles_missing"
width_bits = 14
max_rate_hz = 188411
window_seconds = 1
"""
        observed = self.check(design, "blocked", "counter.wrap")
        self.assertEqual(18, observed["analyses"]["counters"][0]["minimum_width_bits"])
        self.check(design.replace("188411", "16383"))
        self.check(design.replace("188411", "16384"), "blocked", "counter.wrap")
        self.check(design.replace("14", "32"))

    def test_throughput_and_policy_not_physical_timing(self):
        design = _BASIC + """
[[throughput]]
name = "pixels"
clock = "a"
bits_per_beat = 24
required_bps = 1200000000
efficiency = 0.5
"""
        timing = {"setup_margin_ns": 0.5, "hold_margin_ns": 0.2}
        self.manifest["ip"]["quality"] = {"timing": timing}
        result = self.check(design)
        self.assertEqual(0, result["analyses"]["throughput"][0]["margin_bps"])
        self.assertEqual("policy_only", result["analyses"]["timing"][0]["evidence"])
        self.check(design.replace("0.5", "0.4"), "blocked", "throughput.deficit")
        timing["hold_margin_ns"] = -0.01
        self.check(design, "blocked", "timing.invalid")
