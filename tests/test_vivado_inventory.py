from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace

from fpga_flow.models import ToolchainConfig
from fpga_flow.vivado_inventory import inspect_vivado_project, VivadoInventoryError


class VivadoInventoryTests(unittest.TestCase):
    def test_path_only_toolchain(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve()
            (root/"demo.xpr").touch()
            profile=SimpleNamespace(root=root,output_dir=root/"build",state_dir=root/"state",
                                    toolchain_roots=(),toolchains={})
            with patch("fpga_flow.vivado_inventory.discover_toolchain_executable",return_value="vivado"), \
                 patch("fpga_flow.vivado_inventory.probe_toolchain",
                       return_value=SimpleNamespace(ok=False,detail="probe deliberately failed")) as probe:
                result=inspect_vivado_project(SimpleNamespace(profile=profile),"demo.xpr")
                self.assertEqual(result["status"],"failed")
                self.assertEqual(probe.call_args.args[2],("-version",))

    def test_fixed_read_only_query_reports_compile_order_and_hashes_only_local_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'project'
            (root / 'Vivado').mkdir(parents=True)
            (root / 'src').mkdir()
            xpr = root / 'Vivado' / 'demo.xpr'
            xpr.write_text('<Project/>', encoding='utf-8')
            source = root / 'src' / 'top.sv'
            source.write_text('module top; endmodule\n', encoding='utf-8')
            outside = Path(temporary) / 'outside.xdc'
            outside.write_text('set_property PACKAGE_PIN A1 [get_ports clk]\n', encoding='utf-8')
            fake = Path(temporary) / 'fake_vivado.py'
            source64 = base64.b64encode(str(source).encode()).decode()
            outside64 = base64.b64encode(str(outside).encode()).decode()
            fake.write_text(f'''#!/usr/bin/env python3
import base64, pathlib, sys
args=sys.argv[1:]
if '-version' in args:
 print('Vivado v2025.2.1')
 raise SystemExit(0)
script=pathlib.Path(args[args.index('-source')+1]).read_text()
assert 'open_project -read_only' in script
assert 'get_files -compile_order sources -used_in $used_in' in script
assert 'get_files -compile_order constraints -used_in $used_in' in script
print('FPGA_FLOW_FILE\\tsource\\t{source64}\\t{base64.b64encode(b"work").decode()}\\t{base64.b64encode(b"Verilog").decode()}')
print('FPGA_FLOW_FILE\\tconstraint\\t{outside64}\\t\\t')
print('FPGA_FLOW_INVENTORY_COMPLETE')
''', encoding='utf-8')
            fake.chmod(0o755)
            profile = SimpleNamespace(root=root, output_dir=root / 'build',
                state_dir=Path(temporary) / 'state', toolchain_roots=(),
                toolchains={'vivado': ToolchainConfig(
                    'vivado', (sys.executable, str(fake)), ('-version',), '2025.2.1')})
            report = inspect_vivado_project(SimpleNamespace(profile=profile), 'Vivado/demo.xpr')
            self.assertEqual(report['status'], 'succeeded')
            self.assertTrue(report['project_opened_read_only'])
            sources = report['compile_order']['sources']
            self.assertEqual(sources[0]['project_relative_path'], 'src/top.sv')
            self.assertEqual(sources[0]['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
            constraints = report['compile_order']['constraints']
            self.assertFalse(constraints[0]['within_project'])
            self.assertIsNone(constraints[0]['sha256'])
            self.assertTrue(Path(report['diagnostic_dir'], 'report.json').is_file())

    def test_rejects_out_of_project_xpr_and_unknown_use_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'project'
            root.mkdir()
            outside = Path(temporary) / 'outside.xpr'
            outside.write_text('<Project/>', encoding='utf-8')
            profile = SimpleNamespace(root=root, output_dir=root / 'build', state_dir=Path(temporary) / 'state',
                                      toolchain_roots=(), toolchains={})
            engine = SimpleNamespace(profile=profile)
            with self.assertRaisesRegex(VivadoInventoryError, 'project-local'):
                inspect_vivado_project(engine, outside)
            with self.assertRaisesRegex(VivadoInventoryError, 'used_in'):
                inspect_vivado_project(engine, 'inside.xpr', used_in='arbitrary')


if __name__ == '__main__':
    unittest.main()
