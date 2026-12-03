from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import tomllib
import unittest

from fpga_flow.cli import main


class CliV1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.old_config = self.root / 'fpga-flow.toml'
        self.old_config.write_text('''schema_version = 1

[project]
name = "CLI Migration Fixture"

[flow]
output_dir = "build/fpga-flow"

[stages.host]
kind = "build"
inputs = ["src/**"]
outputs = ["build/result.txt"]
command = ["python3.15", "-c", "print('ok')"]
''', encoding='utf-8')
        local_config = self.root / 'state' / 'fpga-flow.local.toml'
        local_config.parent.mkdir()
        self.old_env = os.environ.get('FPGA_FLOW_LOCAL_CONFIG')
        os.environ['FPGA_FLOW_LOCAL_CONFIG'] = str(local_config)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self.old_env is None:
            os.environ.pop('FPGA_FLOW_LOCAL_CONFIG', None)
        else:
            os.environ['FPGA_FLOW_LOCAL_CONFIG'] = self.old_env

    def test_migration_previews_then_applies_and_archives_legacy_file(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = main(['migrate-config', '--source', str(self.old_config)])
        proposal = json.loads(stdout.getvalue())
        self.assertEqual(status, 0)
        self.assertEqual(proposal['status'], 'ready')
        self.assertFalse((self.root / 'fpga-project.toml').exists())
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = main(['migrate-config', '--source', str(self.old_config), '--apply'])
        applied = json.loads(stdout.getvalue())
        self.assertEqual(status, 0)
        self.assertEqual(applied['status'], 'migrated')
        self.assertFalse(self.old_config.exists())
        new_config = tomllib.loads((self.root / 'fpga-project.toml').read_text(encoding='utf-8'))
        self.assertEqual(new_config['schema_version'], 2)
        self.assertTrue(Path(applied['archived_source']).is_file())

    def test_runtime_rejects_legacy_profile_and_points_to_migration(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = main(['--config', str(self.old_config), 'plan'])
        self.assertEqual(status, 1)
        self.assertIn('migrate-config', stderr.getvalue())

    def test_inspect_does_not_execute_tcl(self) -> None:
        project = self.root / 'intake'
        project.mkdir()
        (project / 'build.tcl').write_text('open_project bad; puts [exec touch marker]', encoding='utf-8')
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = main(['inspect', str(project), '--make-manifest'])
        result = json.loads(stdout.getvalue())
        self.assertEqual(status, 0)
        self.assertTrue(result['read_only'])
        self.assertFalse(result['scripts_executed'])
        self.assertIn('manifest_proposal', result)
        self.assertFalse((project / 'marker').exists())
        self.assertTrue(Path(result['report_path']).is_file())


if __name__ == '__main__':
    unittest.main()
