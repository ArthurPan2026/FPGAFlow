from __future__ import annotations

from pathlib import Path
import tempfile
import tomllib
import unittest

from fpga_flow.config import load_profile
from fpga_flow.config_migration import convert_legacy_config
from fpga_flow.engine import FlowEngine


class ProjectDescriptorMigrationTests(unittest.TestCase):
    def test_ip_descriptor_preserves_test_inventory_and_restores_suite_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'ip').mkdir()
            (root / 'tests').mkdir()
            (root / 'VERSION').write_text('1.2.3\n', encoding='utf-8')
            (root / 'ip' / 'component.xml').write_text('<component/>\n', encoding='utf-8')
            (root / 'tests' / 'tb.sv').write_text('module tb; endmodule\n', encoding='utf-8')
            source = root / 'fpga-project.toml'
            source.write_text('''schema_version = 1
[project]
id = "demo-ip"
name = "Demo IP"
profile = "vivado-ip-package"
[tools]
vivado_version = "2025.2.1"
[board]
id = "demo-zynq"
part = "xc7z020clg400-1"
[ip_package]
component_xml = "ip/component.xml"
version_file = "VERSION"
source_roots = ["ip"]
[tests]
source_roots = ["tests"]
default_success_markers = ["TEST_PASS"]
[tests.suite_stages]
default = "sim"
[[tests.bench]]
name = "tb"
suite = "default"
sources = ["tests/tb.sv"]
top = "tb"
[adapters.sim]
command = ["python3", "-c", "print('SIM_PASS')"]
[adapters.package]
command = ["python3", "-c", "print('PACKAGE_PASS')"]
[adapters.release]
command = ["python3", "-c", "print('RELEASE_PASS')"]
''', encoding='utf-8')
            proposal = convert_legacy_config(source)
            manifest = tomllib.loads(proposal['manifest'])
            self.assertEqual(manifest['tests']['suite_stages']['default'], 'sim')
            self.assertEqual(len(manifest['tests']['bench']), 1)
            self.assertEqual(manifest['workflow']['suites']['default'], ['sim'])
            self.assertEqual(manifest['tools']['vivado_version'], '2025.2.1')
            self.assertEqual(manifest['board']['id'], 'demo-zynq')
            self.assertEqual(manifest['package']['component_xml'], 'ip/component.xml')
            self.assertEqual(manifest['package']['version_file'], 'VERSION')
            preview = root / '.preview.toml'
            preview.write_text(proposal['manifest'], encoding='utf-8')
            profile = load_profile(preview)
            self.assertEqual(profile.project_descriptor.package_version, '1.2.3')
            plan = FlowEngine(profile).plan(suite='default')
            self.assertEqual(profile.project_manifest_schema_version, 2)
            self.assertEqual(len(profile.project_descriptor.tests), 1)
            self.assertEqual(plan['status'], 'ready')
            preview.unlink()


if __name__ == '__main__':
    unittest.main()
