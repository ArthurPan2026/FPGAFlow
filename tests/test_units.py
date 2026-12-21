import tempfile
from pathlib import Path
import unittest

from fpga_flow.source_unit import project,bind,inspect
from fpga_flow.delivery_audit import _verify_units
from fpga_flow.physical_query import path_families
from fpga_flow.fingerprint import sha256_file


class Units(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.paths=["child.v","top.sv"]
        (self.root/"child.v").write_bytes(b"module child; endmodule // comment")
        (self.root/"top.sv").write_bytes(b"module top; child u(); endmodule\r\n")
        record,data=project(self.root,self.paths)
        (self.root/"unit.sv").write_bytes(data)
        self.goal={"source_units":{"ref":self.paths}}
        self.subjects={"ref":dict(path="unit.sv",digest=record["unit_sha256"])}

    def test_projection(self):
        self.assertTrue(inspect(self.root,self.paths,"unit.sv")["matches"])
        self.assertFalse(inspect(self.root,self.paths[::-1],"unit.sv")["matches"])
        self.assertIn(b"comment\nmodule top",project(self.root,self.paths)[1])
        with self.assertRaises(ValueError):
            bind(self.root,self.goal,{})

    def test_immutable_replay(self):
        plan=dict(goal=self.goal,subjects=self.subjects,
                  inputs={p:sha256_file(self.root/p) for p in self.paths},
                  source_units=bind(self.root,self.goal,self.subjects))
        _verify_units(self.root,plan)
        (self.root/"child.v").write_bytes(b"module changed; endmodule")
        with self.assertRaises(ValueError):
            _verify_units(self.root,plan)
        record,data=project(self.root,self.paths)
        (self.root/"unit.sv").write_bytes(data)
        self.subjects["ref"]["digest"]=record["unit_sha256"]
        with self.assertRaises(ValueError):
            _verify_units(self.root,plan)

    def test_dependency_rejection(self):
        for paths in (["top.sv"]*2,["top.sv","../escape.sv"],["top.sv"]):
            with self.assertRaises(ValueError):
                project(self.root,paths)
        for raw in (b"\x60include foo",b"$readmemh",b"$fopen",b"\x60define A 1"):
            (self.root/"child.v").write_bytes(raw)
            with self.assertRaises(ValueError):
                project(self.root,self.paths)

    def test_families(self):
        def path(kind,slack):
            return f"""Slack (VIOLATED) : {slack}ns
 Source: top/a/reg/C
 Destination: top/b/load/D
 Path Type: {kind} (Max)
 Path Group: sys
 Data Path Delay: 2.0ns (logic 0.2ns (10%) route 1.8ns (90%))
 Logic Levels: 1
"""
        r=path_families((path("Setup",-.1)+path("Setup",-.3)+path("Hold",-.2)).splitlines(),1)
        self.assertEqual((r["groups"],r["records"],len(r["entries"])),(2,3,1))
        item=r["entries"][0]
        self.assertEqual(item["distinct_capture_pins"],1)
        self.assertEqual(item["worst"]["slack_ns"],-.3)
        self.assertEqual(item["route_dominated"],2)
        self.assertEqual(r["by_kind"]["hold"]["records"],1)
        mixed=path_families((path("Hold",-.2)+path("Hold",-.1).replace("top/b/","top/c/")+
                             path("Setup",-.05)).splitlines(),2)
        self.assertEqual([e["kind"] for e in mixed["entries"]],["hold","setup"])
        self.assertEqual(path_families([])["entries"],[])
