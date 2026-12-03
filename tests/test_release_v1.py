from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fpga_flow.approvals import issue_plan_approval
from fpga_flow.config import load_profile
from fpga_flow.engine import FlowEngine
from fpga_flow.intake import project_manifest_template
from fpga_flow.release_v1 import ReleaseError, execute_release_plan, plan_release
from fpga_flow.task_journal import TaskJournal


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        (self.root / 'src').mkdir(parents=True)
        (self.root / 'tests').mkdir()
        (self.root / 'src' / 'top.c').write_text('int top(void) { return 0; }\n', encoding='utf-8')
        (self.root / 'tests' / 'smoke.py').write_text('# required fast smoke\n', encoding='utf-8')
        (self.root / 'tests' / 'slow.py').write_text('# optional regression\n', encoding='utf-8')
        self.config = self.root / 'fpga-project.toml'
        base = project_manifest_template({
            'project_root': str(self.root), 'intake_id': 'release-fixture',
            'summary': {'project_type': 'directory'},
        }, project_id='release-demo')
        build_command = (
            "import os;from pathlib import Path;"
            "p=Path(os.environ['FPGA_FLOW_OUTPUT_DIR'])/'bit.txt';"
            "p.parent.mkdir(parents=True,exist_ok=True);p.write_text('bitstream')"
        )
        smoke_command = (
            "import os;from pathlib import Path;"
            "p=Path(os.environ['FPGA_FLOW_OUTPUT_DIR'])/'smoke.txt';"
            "p.parent.mkdir(parents=True,exist_ok=True);p.write_text('pass');print('SMOKE_PASS')"
        )
        slow_command = (
            "import os;from pathlib import Path;"
            "p=Path(os.environ['FPGA_FLOW_OUTPUT_DIR'])/'slow.txt';"
            "p.parent.mkdir(parents=True,exist_ok=True);p.write_text('slow');print('SLOW_PASS')"
        )
        base = base.replace('[workflow.stages]\n',
            '[workflow.stages.build]\nkind = "build"\ninputs = ["src/top.c"]\n'
            'outputs = ["build/fpga-flow/bit.txt"]\n'
            f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(build_command)}]\n\n'
            '[workflow.stages.smoke]\nkind = "test"\nneeds = ["build"]\ninputs = ["tests/smoke.py"]\n'
            'outputs = ["build/fpga-flow/smoke.txt"]\n'
            f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(smoke_command)}]\n'
            'success_markers = ["SMOKE_PASS"]\n\n'
            '[workflow.stages.slow]\nkind = "test"\ninputs = ["tests/slow.py"]\n'
            'outputs = ["build/fpga-flow/slow.txt"]\n'
            f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(slow_command)}]\n'
            'success_markers = ["SLOW_PASS"]\n', 1)
        base = base.replace('[workflow.suites]\n',
            '[workflow.suites]\nsmoke = ["smoke"]\noptional_regression = ["slow"]\n', 1)
        base = base.replace('required_suites = []',
            'required_suites = ["smoke"]\noptional_suites = ["optional_regression"]', 1)
        base = base.replace('[delivery]\nformat = "local_bundle"',
            '[delivery]\nformat = "local_bundle"\nartifacts = { source = "src/top.c" }', 1)
        self.config.write_text(base, encoding='utf-8')
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.root)], check=True)
        subprocess.run(['git', '-C', str(self.root), 'config', 'user.email', 'release@example.invalid'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'config', 'user.name', 'Release Test'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'commit', '-qm', 'baseline'], check=True)
        (self.root / 'src' / 'top.c').write_text('int top(void) { return 1; }\n', encoding='utf-8')
        self.old_state = os.environ.get('FPGA_FLOW_STATE_ROOT')
        os.environ['FPGA_FLOW_STATE_ROOT'] = str(self.root / 'host-state')
        self.addCleanup(self._restore_state_root)
        self.engine = FlowEngine(load_profile(self.config))

    def _restore_state_root(self) -> None:
        if self.old_state is None:
            os.environ.pop('FPGA_FLOW_STATE_ROOT', None)
        else:
            os.environ['FPGA_FLOW_STATE_ROOT'] = self.old_state

    def test_release_runs_required_gate_skips_optional_and_creates_auditable_bundle(self) -> None:
        journal = TaskJournal(self.engine.profile.state_dir)
        task = journal.create('Cut a stable point', self.root, project_id='release-demo', mode='release')
        plan = plan_release(self.engine, '1.0.0', task_id=task['task_id'])
        self.assertEqual(plan['status'], 'ready')
        self.assertEqual(plan['skipped_optional_suites'], ['optional_regression'])
        self.assertFalse(plan['commands_launched'])
        result = execute_release_plan(self.engine, plan['plan_id'])
        self.assertEqual(result['status'], 'released')
        executed = {stage['stage'] for stage in result['release']['stages']}
        self.assertEqual(executed, {'build', 'smoke'})
        with zipfile.ZipFile(result['delivery']['archive']) as archive:
            self.assertIn('delivery.json', archive.namelist())
            self.assertIn('changes.patch', archive.namelist())
            patch_text = archive.read('changes.patch').decode('utf-8')
            self.assertIn('src/top.c', patch_text)
            self.assertNotIn('build/fpga-flow/runs', patch_text)
            manifest = json.loads(archive.read('delivery.json'))
        self.assertEqual(manifest['version'], '1.0.0')
        self.assertEqual(manifest['gates'][0]['status'], 'succeeded')
        record = journal.read(task['task_id'])
        self.assertEqual(record['delivery_id'], result['delivery']['delivery_id'])
        self.assertEqual(record['acceptance'][-1]['status'], 'released')

    def test_strict_release_requires_one_use_approval_for_the_exact_plan(self) -> None:
        text = self.config.read_text(encoding='utf-8').replace('[iteration]\n', '[iteration]\nstrict_mode = true\n', 1)
        self.config.write_text(text, encoding='utf-8')
        self.engine = FlowEngine(load_profile(self.config))
        plan = plan_release(self.engine, '1.0.1')
        with self.assertRaisesRegex(ReleaseError, 'one-time approval'):
            execute_release_plan(self.engine, plan['plan_id'])
        approval = issue_plan_approval(self.engine.profile.state_dir, plan['plan_id'],
                                       f"AUTHORIZE {plan['plan_id']}")
        result = execute_release_plan(self.engine, plan['plan_id'], approval_id=approval['approval_id'])
        self.assertEqual(result['status'], 'released')
        with self.assertRaisesRegex(ReleaseError, 'already been consumed'):
            execute_release_plan(self.engine, plan['plan_id'], approval_id=approval['approval_id'])

    def test_release_plan_rejects_source_changes_after_review(self) -> None:
        plan = plan_release(self.engine, '1.0.2')
        (self.root / 'src' / 'top.c').write_text('int top(void) { return 2; }\n', encoding='utf-8')
        with self.assertRaisesRegex(ReleaseError, 'inputs changed'):
            execute_release_plan(self.engine, plan['plan_id'])
        self.assertEqual(self.engine.history()['count'], 0)


if __name__ == '__main__':
    unittest.main()
