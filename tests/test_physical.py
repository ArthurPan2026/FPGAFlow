import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from fpga_flow import knowledge, physical
from fpga_flow.fingerprint import sha256_file
from fpga_flow.physical_data import summarize
from fpga_flow.physical_query import query, render_map, _path_nets


PART = "xc7z020clg400-1"


class PhysicalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.engine = SimpleNamespace(profile=SimpleNamespace(root=self.root),
            store=SimpleNamespace(_safe_output_path=lambda *args: self.root.joinpath("build", *args)))
        self.path = self.root / "unit.dcp"
        with zipfile.ZipFile(self.path, "w") as archive:
            archive.writestr("dcp.xml", f'<Checkpoint><PRODUCT Name="Vivado v2025.2.1 (64-bit)"/>'
                             f'<Part Name="{PART}"/><Top Name="top"/></Checkpoint>')
        self.sha = sha256_file(self.path)
        self.state = {"schema_version": 1, "vivado_version": "2025.2.1", "design_fingerprint": "a"*64,
                      "checkpoints": {"routed": {"path": "unit.dcp", "size": self.path.stat().st_size,
                                                  "sha256": self.sha}}}
        (self.root / "state.json").write_text(json.dumps(self.state))
        self.tools = self.enterContext(patch("fpga_flow.physical._tools", return_value={"vivado": str(Path(sys.executable).resolve())}))
        self.run_tool = self.enterContext(patch("fpga_flow.physical._run", side_effect=AssertionError("EDA")))
        self.extract = self.enterContext(patch("fpga_flow.physical._extract", side_effect=self.emit))

    def emit(self, work, tools, identity, *, placed=True, rw=True):
        self.assertEqual(sha256_file(work / "input.dcp"), self.sha)
        def write(name, data):
            (work / name).write_text(data)
        write("metadata.tsv", f"2025.2.1\t{PART}\tcheckpoint_input\n")
        write("cells.tsv", "top/a/l1\tLUT5\tSLICE_X0Y0\tSLICEL.A5LUT\n"
              "top/b/l2\tLUT6\tSLICE_X0Y0\tSLICEL.A6LUT\n"
              "top/a/ff\tFDRE\tSLICE_X0Y0\tSLICEL.AFF\n"
              "top/b/m\tRAMB18E1\tRAMB18_X0Y0\tRAMB18E1.RAMB18E1\n"
              if placed else "top/a/l1\tLUT5\t\t\n")
        if placed:
            write("sites.tsv", "SLICE_X0Y0\tX0Y0\nRAMB36_X0Y0\tX0Y0\nRAMB18_X0Y0\tX0Y0\n")
        write("memory.tsv", "top/b/m\t9\t9\t9\t9\tTDP\t0\t0\t\n")
        write("nets.tsv", "top/n\t3\tSIGNAL\nstatic\t100\tPOWER\n")
        write("utilization.rpt", f"| Design : top\n| Device : {PART}\n| Design State : Routed\n"
              "| Slice | 1 | 0 | 0 | 1 | 100 |\n"
              "| Slice LUTs | 1 | 0 | 0 | 4 | 25 |\n| Slice Registers | 1 | 0 | 0 | 8 | 12.5 |\n"
              "| Block RAM Tile | 0.5 | 0 | 0 | 1 | 50 |\n| DSPs | 0 | 0 | 0 | 1 | 0 |\n")
        backend = "rapidwright-physical" if rw else "vivado"
        if rw:
            write("physical.tsv", "top/n\t2\t9\t4\tX0Y0\tA\tB\tWIRE\nVCC\t50\t50\t2\t\t\t\tVCC\n")
            write("leaves.tsv", "top/a/l1\tLUT5\n")
        return {"backend": backend, "summary": summarize(work, identity, backend), "warnings": [], "warning_count": 0}

    def index(self):
        return physical.index_checkpoint(self.engine, "routed", state="state.json", part=PART, top="top")

    def test_identity_rejections_before_launch(self):
        for opts in ({}, {"sha256": "0"*64}, {"sha256": self.sha, "top": "bad"},
                     {"sha256": self.sha, "part": "bad"}):
            with self.assertRaises(ValueError):
                physical.index_checkpoint(self.engine, "unit.dcp", **opts)
        for name in ("../unit.dcp", str(self.path)):
            with self.assertRaises(ValueError):
                physical.identify(self.root, name, sha256=self.sha)
        self.state["vivado_version"] = "2025.1"
        (self.root / "state.json").write_text(json.dumps(self.state))
        with self.assertRaises(ValueError):
            self.index()
        self.path.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "metadata"):
            physical.index_checkpoint(self.engine, "unit.dcp", sha256=sha256_file(self.path))
        self.tools.assert_not_called()
        self.extract.assert_not_called()

    def test_symlink_rejected(self):
        try:
            (self.root / "alias.dcp").symlink_to(self.path)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            physical.identify(self.root, "alias.dcp", sha256=self.sha)

    def test_cached_reads_and_tamper(self):
        first, second = self.index(), self.index()
        self.assertTrue(first["commands_launched"])
        self.assertTrue(second["cache_hit"])
        self.extract.assert_called_once()
        self.tools.side_effect = AssertionError("Lookup must not require a tool")
        index_id = first["index_id"]
        self.assertEqual(query(self.engine, view="list")["entries"][0]["index_id"], index_id)
        self.assertFalse(query(self.engine, index_id)["commands_launched"])
        folder = physical._cache(self.engine) / index_id
        self.assertFalse((folder / "input.dcp").exists())
        (folder / "groups.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "modified"):
            query(self.engine, index_id, "hierarchy")
        (folder / "index.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "digest"):
            query(self.engine, index_id)
        self.assertEqual(query(self.engine, view="list")["entries"][0]["issue"], "stale-or-invalid")

    def test_source_mutation(self):
        index_id = self.index()["index_id"]
        self.path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            query(self.engine, index_id)

    def test_midflight_mutation_aborts_publication(self):
        def mutate(*args):
            self.path.write_bytes(b"changed")
            return self.emit(*args)
        self.extract.side_effect = mutate
        with self.assertRaises(ValueError):
            self.index()
        self.assertEqual(list(physical._cache(self.engine).iterdir()), [])

    def test_counts_and_scope(self):
        result = self.index()
        summary = result["summary"]
        self.assertEqual(summary["cross_parent_lut_slots"], 1)
        self.assertTrue(all(v["match"] for v in summary["resource_check"].values()), summary["resource_check"])
        key = result["index_id"]
        rows = query(self.engine, key, "hierarchy", sort="lut")["entries"]
        self.assertEqual((rows[0]["path"], rows[0]["lut"]), ("top", 1))
        self.assertEqual(query(self.engine, key, "memory", prefix="top/b")["bram_tiles"], .5)
        self.assertEqual(query(self.engine, key, "cells", prefix="top/bad")["entries"], [])
        self.assertEqual(query(self.engine, key, "leaves")["entries"][0]["type"], "LUT5")
        self.assertEqual(query(self.engine, key, "memory")["largest_direct_owners"][0]["path"], "top/b")
        fan = query(self.engine, key, "fanout")["entries"]
        self.assertEqual(len(fan), 1)
        self.assertEqual((fan[0]["flat_pin_count"], fan[0]["site_pin_fanout"], fan[0]["pip_count"]), (3, 2, 9))
        self.assertIn("50.0%", render_map(query(self.engine, key, "map")))
        self.assertEqual(query(self.engine, key)["occupied_slices"]["percent"], 100)
        self.assertEqual(query(self.engine, key, "regions")["bram_owners_by_region"]["X0Y0"],
                         [{"path": "top/b", "bram_tiles": .5}])
        risk = query(self.engine, key, "risk")
        self.assertIn("incomplete-physical-evidence", risk["review_reasons"])
        self.assertFalse(risk["automatic_retry"] or risk["reuse_authorized"])
        self.assertEqual(query(self.engine, key, "compare", other_id=key)["delta_other_minus_current"]["Slice LUTs"], 0)
        for opts in ({"limit": 101}, {"depth": 0}, {"view": "index"}, {"prefix": "top"}):
            with self.assertRaises(ValueError):
                query(self.engine, key, **opts)

    def test_no_fabricated_physical_results(self):
        self.extract.side_effect = lambda *args: self.emit(*args, placed=False, rw=False)
        key = self.index()["index_id"]
        with self.assertRaises(ValueError):
            query(self.engine, key, "leaves")
        self.assertIn("inspect-routed-checkpoint", query(self.engine, key, "risk")["next_checks"])
        self.assertFalse(query(self.engine, key, "hierarchy")["physical_lut_ff_available"])
        self.assertIsNone(query(self.engine, key)["summary"]["resource_check"]["lut"]["match"])
        self.assertNotIn("site_pin_fanout", query(self.engine, key, "fanout")["entries"][0])
        with self.assertRaises(ValueError):
            render_map(query(self.engine, key, "map"))

    def test_only_exact_data_path_nets_join(self):
        key = self.index()["index_id"]
        folder, info = physical._load(self.engine, key)
        report = folder / "timing_summary.rpt"
        report.write_text("Slack (MET) : 0.125ns\n Source: a/C\n Destination: b/D\n Path Type: Setup\n"
                          " net (fo=5, routed) 0.1 0.1 clk\n a/C\n net (fo=2, routed) 0.2 0.3 top/n\n"
                          " net (fo=2, routed) 0.2 0.5 n\n b/D\n net (fo=5, routed) 0.1 0.4 clk\n")
        info["files"][report.name] = sha256_file(report)
        path = {"source": "a/C", "destination": "b/D", "slack_ns": .125}
        _path_nets(folder, info, {"worst_detailed": {"setup": path}})
        self.assertEqual([v["name"] for v in path["data_nets"]], ["top/n", "n"])
        self.assertEqual(path["data_nets"][0]["physical"]["pip_count"], 9)
        self.assertNotIn("physical", path["data_nets"][1])

    def test_guidance(self):
        self.assertEqual(knowledge.query("show", "PPA-004")["origin"], "bundled")
