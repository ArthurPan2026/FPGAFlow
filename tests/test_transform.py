"""Tests for closed-template transforms, bounded references and receipts."""
from contextlib import nullcontext
from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fpga_flow.transform import _balance, _resources, transform
from fpga_flow.transform_kernels import describe, generate, _reference, _vectors


LIMITS = {"lut":32, "ff":32, "dsp":0, "bram":0, "ram_cells":32}
SMALL = {"kind":"narrow", "left_bits":3, "right_bits":4, "port_bits":16, "signed":False,
         "allowed_latency_edges":1, "limits":LIMITS}
PIPE = {**SMALL, "kind":"pipeline", "allowed_latency_edges":2}
RAM = {"kind":"storage", "address_bits":8, "word_bits":3, "collision":"forward-new-data",
       "initial":"zero", "latency_edges":1, "limits":LIMITS}


class KernelTests(unittest.TestCase):
    def test_unsigned_width_is_sufficient_and_minimal(self):
        spec = describe(SMALL)
        self.assertEqual(spec["minimum_result_bits"],7)
        values = [z for v,z in _reference(SMALL, _vectors(SMALL),True) if v]
        self.assertEqual([min(values), max(values)], [0,112])
        self.assertEqual(len({v[3:5] for v in _vectors(SMALL) if v[:3]==(1,1,1)}),128)
        self.assertEqual(generate(SMALL)[0]["gate.hex"],generate(SMALL)[0]["base.hex"])
        for change in ({"port_bits":7}, {"left_bits":8,"right_bits":8,"port_bits":32}):
            with self.assertRaises(ValueError):
                describe({**SMALL,**change})

    def test_stall_and_reset_in_flight(self):
        vectors = [(1,1,1,3,2,0), (1,0,0,1,1,0), (1,1,1,7,15,0), (1,0,0,0,0,0),
                   (0,0,1,0,0,0), (1,1,0,0,0,0)]
        self.assertEqual(list(_reference(PIPE,vectors,True)),
                         [(0,0),(0,0),(1,9),(1,9),(0,0),(0,0)])
        self.assertNotEqual(generate(PIPE)[0]["gate.hex"],generate(PIPE)[0]["base.hex"])

    @unittest.skipUnless(os.name == "posix" and find_spec("jsonschema"), "POSIX simulation extra")
    def test_child_path_ignores_venv_but_tracks_resolution_and_runtime(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.Popen",side_effect=AssertionError("no command")):
            root = Path(tmp).resolve()
            e = SimpleNamespace(profile=SimpleNamespace(root=root,project_id="fixture"),
                                store=SimpleNamespace(_safe_output_path=lambda *p:root.joinpath("out",*p)))
            (root/"transforms.json").write_text(json.dumps(
                {"version":1,"family":"xc7","kernels":{"narrow":SMALL}}))
            package = root/"tools"
            binaries = package/"bin"
            python = root/"only-python"/"bin"
            binaries.mkdir(parents=True)
            python.mkdir(parents=True)
            for exe in [binaries/name for name in ("yosys","iverilog","vvp","yosys-abc")] + [python/"python"]:
                exe.write_bytes(b"tool"); exe.chmod(0o755)
            env = {"PATH":str(binaries)}
            with patch.dict(os.environ,env,clear=True):
                first = transform(e)
                os.environ["PATH"] = os.pathsep.join([str(python),str(binaries)])
                self.assertEqual(transform(e)["plan_id"],first["plan_id"])
                self.assertNotIn(str(python),transform(e)["tools"]["launcher"]["search_path"])
                for helper in ("iverilog","yosys-abc","ivlpp","sh"):
                    shadow = python/helper
                    shadow.write_bytes(b"different")
                    shadow.chmod(0o755)
                    self.assertNotEqual(transform(e)["plan_id"],first["plan_id"])
                    shadow.unlink()
                for relative in ("share/yosys/xilinx/cells_sim.v","libexec/ivlpp",
                                 "libexec/yosys-abc","lib/ivl/vvp.tgt","libexec/yosys","lib/libffi.so.8"):
                    asset = package/relative
                    asset.parent.mkdir(parents=True,exist_ok=True)
                    asset.write_bytes(b"v1")
                    old = transform(e)
                    asset.write_bytes(b"v2")
                    self.assertNotEqual(transform(e)["plan_id"],old["plan_id"],relative)
                self.assertFalse((root/"out").exists())

    def test_forward_collision_and_retain_storage(self):
        vectors = [(1,1,1,255,255,5),(0,1,1,255,255,0),(1,0,1,0,255,0),(1,0,1,0,0,0)]
        self.assertEqual(list(_reference(RAM,vectors,True)),[(1,5),(0,0),(1,5),(1,0)])
        files, count = generate(RAM)
        self.assertEqual(count,1284)
        self.assertIn('ram_style = "distributed"',files["gate.sv"])
        self.assertIn('ram_style = "block"',files["base.sv"])
        self.assertNotIn("miter.sv",files)

    def test_resource_limits_block_otherwise_better_candidate(self):
        def summary(*cells):
            instances = {str(i):{"type":name} for i,name in enumerate(cells)}
            return _resources({"modules":{"top":{"cells":instances}}},"top")
        before = summary("LUT6","RAMB18E1","FDRE")
        after = summary("LUT2","RAM64M","FDRE")
        diff = _balance(before,after,RAM)
        self.assertEqual(diff["delta"]["bram"],-.5)
        self.assertEqual(diff["delta"]["ram_cells"],1)
        self.assertEqual(diff["outcome"],"tradeoff")
        self.assertFalse(diff["adopt"])
        strict = {**RAM,"limits":{**LIMITS,"ram_cells":0}}
        self.assertEqual(_balance(before,after,strict)["outcome"],"rejected")
        with self.assertRaises(ValueError):
            summary("$mem")

    @unittest.skipUnless(find_spec("jsonschema"),"simulation extra")
    def test_receipt_reevaluation_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp, patch("fpga_flow.transform._toolchain",return_value={}), \
                patch("subprocess.Popen",side_effect=AssertionError("no command")):
            root = Path(tmp).resolve()
            e = SimpleNamespace(profile=SimpleNamespace(root=root, project_id="test"),
                                store=SimpleNamespace(_safe_output_path=lambda *p:root.joinpath("out",*p)),
                                _mutation_guard=lambda _:nullcontext())
            manifest = root/"transforms.json"
            doc = {"version":1,"family":"xc7","kernels":{"narrow":dict(SMALL)}}
            manifest.write_text(json.dumps(doc))
            plan = transform(e)
            def fake(path,case,files,count,tools,deadline,row):
                for f,data in files.items():
                    (path/f).write_text(data)
                for top in ("base","gate"):
                    (path/(top+".json")).write_text(json.dumps({"modules":{
                        top:{"cells":{"one":{"type":"LUT3"}}}}}))
                row.update(status="passed",resources={"violations":[]})
            with patch("fpga_flow.transform._execute",side_effect=fake) as execute:
                first = transform(e,"run",plan_id=plan["plan_id"])
                self.assertEqual(first["status"],"passed")
                doc["kernels"]["narrow"]["limits"] = {**LIMITS,"lut":0}
                manifest.write_text(json.dumps(doc))
                stricter = transform(e)
                replay = transform(e,"run",plan_id=stricter["plan_id"])
                self.assertEqual(replay["status"],"failed")
                self.assertTrue(replay["kernels"][0]["reused"])
                self.assertEqual(execute.call_count,1)
                (root/first["kernels"][0]["path"]/"gate.sv").write_text("mutated")
                with self.assertRaisesRegex(ValueError,"Changed transformation artifacts"):
                    transform(e,"show")

    @unittest.skipUnless(find_spec("jsonschema"),"simulation extra")
    def test_untrusted_options_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp, patch("fpga_flow.transform._toolchain",return_value={}), \
                patch("subprocess.Popen",side_effect=AssertionError("no command")):
            root=Path(tmp).resolve()
            f=root/"transforms.json"
            e=SimpleNamespace(profile=SimpleNamespace(root=root,project_id="test"),
                              store=SimpleNamespace(_safe_output_path=lambda *p:root.joinpath("out",*p)),
                              _mutation_guard=lambda _:nullcontext())
            def write(spec):
                f.write_text(json.dumps({"version":1,"family":"xc7","kernels":{"case":spec}}))
            for invalid in ({**SMALL,"signed":True},{**PIPE,"allowed_latency_edges":1},
                            {**RAM,"collision":"ambiguous"},{**RAM,"script":"call-me"}):
                write(invalid)
                with self.assertRaises(ValueError):
                    transform(e)
            write(SMALL)
            plan=transform(e)
            self.assertEqual(plan["status"],"planned")
            self.assertEqual(transform(e,"show")["status"],"incomplete")
            with self.assertRaises(ValueError):
                transform(e,"run",plan_id=plan["plan_id"],seconds=1)
            write({**SMALL,"limits":{**LIMITS,"lut":1}})
            strict=transform(e)
            self.assertEqual(strict["kernels"][0]["key"],plan["kernels"][0]["key"])
            self.assertNotEqual(strict["plan_id"],plan["plan_id"])
            with self.assertRaises(ValueError):
                transform(e,"run",plan_id=plan["plan_id"])
            self.assertFalse((root/"out").exists())
