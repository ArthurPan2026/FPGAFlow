from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile
from types import SimpleNamespace

from fpga_flow.delivery_v1 import create_delivery
from fpga_flow.release_v1 import _project_patch


class DeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        (self.root / 'build').mkdir()
        (self.root / 'build' / 'bitstream.bit').write_bytes(b'bitstream-fixture')
        self.profile = SimpleNamespace(
            root=self.root, delivery_policy={'artifacts': {'bitstream': 'build/bitstream.bit'}},
            bundle=None, project_id='demo', project_name='Demo', default_target='target-default',
            toolchains={'vivado': SimpleNamespace(expected_version='2025.2.1')},
        )
        self.source = {'kind': 'snapshot', 'snapshot_sha256': 'a' * 64, 'file_count': 3}

    def test_local_bundle_is_deterministic_and_does_not_include_itself(self) -> None:
        first = create_delivery(self.profile, version='1.0.0', source_identity=self.source,
            run_ids=['run-1'], gate_results=[{'stage': 'host', 'status': 'succeeded'}],
            toolchain_versions={'vivado': 'Vivado v2025.2.1'}, target='zybo',
            patch_text='diff --git a/src.v b/src.v\n', directory='build/delivery-a')
        second = create_delivery(self.profile, version='1.0.0', source_identity=self.source,
            run_ids=['run-1'], gate_results=[{'stage': 'host', 'status': 'succeeded'}],
            toolchain_versions={'vivado': 'Vivado v2025.2.1'}, target='zybo',
            patch_text='diff --git a/src.v b/src.v\n', directory='build/delivery-b')
        self.assertEqual(first['archive_sha256'], second['archive_sha256'])
        with zipfile.ZipFile(first['archive']) as archive:
            names = archive.namelist()
            self.assertEqual(names, ['bitstream.bit', 'changes.patch', 'delivery.json'])
            manifest = json.loads(archive.read('delivery.json'))
        self.assertEqual(manifest['target'], 'zybo')
        self.assertEqual(manifest['toolchains']['vivado']['used_version'], 'Vivado v2025.2.1')
        self.assertEqual(manifest['artifacts'][0]['sha256'], __import__('hashlib').sha256(b'bitstream-fixture').hexdigest())

    def test_delivery_rejects_artifact_outside_project(self) -> None:
        with self.assertRaises(ValueError):
            create_delivery(self.profile, version='1', source_identity=self.source,
                run_ids=[], gate_results=[], artifacts={'escape': '../outside.bin'})

    def test_non_git_task_checkpoint_produces_a_reviewable_text_patch(self) -> None:
        from fpga_flow.checkpoints import begin_checkpoint, complete_checkpoint
        from fpga_flow.release_v1 import _task_checkpoint_patch
        from fpga_flow.task_journal import TaskJournal
        source = self.root / "src" / "top.c"
        source.parent.mkdir(parents=True)
        source.write_text("int top(void) { return 0; }\n", encoding="utf-8")
        state = self.root.parent / "task-state"
        journal = TaskJournal(state)
        task = journal.create("Update top", self.root, project_id="demo")
        begin_checkpoint(self.root, state, "non-git-1", ["src/top.c"], label="top edit",
                         task_id=task["task_id"])
        source.write_text("int top(void) { return 1; }\n", encoding="utf-8")
        complete_checkpoint(state, self.root, "non-git-1", passed=True)
        fake_engine = SimpleNamespace(profile=SimpleNamespace(root=self.root, state_dir=state))
        patch_text, unavailable = _task_checkpoint_patch(fake_engine, task["task_id"])
        self.assertIsNone(unavailable)
        self.assertIn("src/top.c", patch_text)
        self.assertIn("-int top(void) { return 0; }", patch_text)
        self.assertIn("+int top(void) { return 1; }", patch_text)

    def test_patch_is_scoped_to_nested_project_root(self) -> None:
        repo = Path(self.temp.name) / 'repo'
        project = repo / 'Projects' / 'Test'
        sibling = repo / 'Projects' / 'Other'
        project.mkdir(parents=True)
        sibling.mkdir(parents=True)
        (project / 'rtl.v').write_text('module before; endmodule\n', encoding='utf-8')
        (sibling / 'secret.txt').write_text('parent sibling\n', encoding='utf-8')
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
        subprocess.run(['git', '-C', str(repo), 'config', 'user.email', 'test@example.invalid'], check=True)
        subprocess.run(['git', '-C', str(repo), 'config', 'user.name', 'Test'], check=True)
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(repo), 'commit', '-qm', 'baseline'], check=True)
        (project / 'rtl.v').write_text('module changed; endmodule\n', encoding='utf-8')
        (sibling / 'secret.txt').write_text('changed parent sibling\n', encoding='utf-8')
        (project / 'agent-new.txt').write_text('new project evidence\n', encoding='utf-8')
        (project / 'build' / 'fpga-flow').mkdir(parents=True, exist_ok=True)
        (project / 'build' / 'fpga-flow' / 'runs.json').write_text('generated output\n', encoding='utf-8')
        patch = _project_patch(SimpleNamespace(profile=SimpleNamespace(root=project,
            output_dir=project / 'build' / 'fpga-flow', state_dir=None)))
        self.assertIsNotNone(patch)
        self.assertIn('Projects/Test/rtl.v', patch)
        self.assertIn('Projects/Test/agent-new.txt', patch)
        self.assertNotIn('Projects/Other', patch)
        self.assertNotIn('parent sibling', patch)
        self.assertNotIn('runs.json', patch)
        patch_file = Path(self.temp.name) / 'project-review.patch'
        patch_file.write_text(patch, encoding='utf-8')
        checked = subprocess.run(['git', '-C', str(repo), 'apply', '--reverse', '--check', str(patch_file)],
                                 capture_output=True, text=True, check=False)
        self.assertEqual(checked.returncode, 0, checked.stderr)


if __name__ == '__main__':
    unittest.main()
