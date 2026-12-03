from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from fpga_flow.checkpoints import begin_checkpoint, complete_checkpoint, rollback_checkpoint
from fpga_flow.task_journal import TaskJournal


class IterationStateTests(unittest.TestCase):
    def test_checkpoint_rollback_restores_agent_changes_and_preserves_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            state = Path(temporary) / "state"
            (root / "src").mkdir(parents=True)
            source = root / "src/main.c"
            source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            journal = TaskJournal(state)
            task = journal.create("Add frame counter", root, project_id="demo")
            record = begin_checkpoint(root, state, "iteration-1",
                                      ["src/main.c", "generated/settings.h"],
                                      label="Add frame counter", task_id=task["task_id"])
            source.write_text("int main(void) { return 1; }\n", encoding="utf-8")
            (root / "generated").mkdir()
            (root / "generated/settings.h").write_text("#define READY 1\n", encoding="utf-8")
            complete_checkpoint(state, root, "iteration-1", passed=False, run_ids=["run-failed"])

            result = rollback_checkpoint(state, root, "iteration-1")
            self.assertEqual(result["status"], "rolled_back")
            self.assertEqual(source.read_text(encoding="utf-8"), "int main(void) { return 0; }\n")
            self.assertFalse((root / "generated/settings.h").exists())
            self.assertEqual(record["checkpoint_id"], "iteration-1")
            self.assertTrue((state / "checkpoints/iteration-1/checkpoint.json").is_file())
            task_record = journal.read(task["task_id"])
            self.assertIn("iteration-1", task_record["checkpoints"])
            self.assertEqual(task_record["acceptance"][-1]["status"], "failed")

    def test_rollback_does_not_overwrite_a_later_user_edit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            state = Path(temporary) / "state"
            root.mkdir()
            source = root / "main.c"
            source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            begin_checkpoint(root, state, "iteration-2", ["main.c"], label="Try change")
            source.write_text("int main(void) { return 1; }\n", encoding="utf-8")
            complete_checkpoint(state, root, "iteration-2", passed=False)
            source.write_text("int main(void) { return 2; }\n", encoding="utf-8")

            result = rollback_checkpoint(state, root, "iteration-2")
            self.assertEqual(result["status"], "conflict")
            self.assertEqual(source.read_text(encoding="utf-8"), "int main(void) { return 2; }\n")

    def test_task_handoff_is_exported_outside_project(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            state = Path(temporary) / "flow-state"
            root.mkdir()
            journal = TaskJournal(state)
            task = journal.create("Inspect legacy project", root, project_id="legacy-a",
                                  source_identity={"snapshot_sha256": "abc"}, owner_agent="codex")
            journal.update(task["task_id"], {"decisions": ["use native SDK path"],
                                            "next_action": "locate 2018.2 host"})
            handoff = journal.export_handoff(task["task_id"])
            self.assertTrue(Path(handoff["outputs"]["json"]).is_file())
            self.assertTrue(Path(handoff["outputs"]["markdown"]).is_file())
            self.assertIn("use native SDK path", Path(handoff["outputs"]["markdown"]).read_text(encoding="utf-8"))
            self.assertFalse((root / "task-state.json").exists())


    def test_fast_plan_runs_only_mapped_stage_and_required_suite(self) -> None:
        import json
        import os
        import sys
        from unittest.mock import patch
        from fpga_flow.config import load_profile
        from fpga_flow.engine import FlowEngine
        from fpga_flow.intake import project_manifest_template
        from fpga_flow.iteration import execute_iteration_plan, plan_iteration

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "src/app.c").write_text("int app = 0;\n", encoding="utf-8")
            (root / "tests/smoke.py").write_text("# fast smoke fixture\n", encoding="utf-8")
            manifest = root / "fpga-project.toml"
            text = project_manifest_template({
                "project_root": str(root), "intake_id": "iteration-test",
                "summary": {"project_type": "directory"},
            }, project_id="iteration-demo")
            app_command = (
                "import os;from pathlib import Path;"
                "p=Path(os.environ['FPGA_FLOW_OUTPUT_DIR'])/'app.txt';"
                "p.parent.mkdir(parents=True,exist_ok=True);p.write_text('app')"
            )
            smoke_command = (
                "import os;from pathlib import Path;"
                "p=Path(os.environ['FPGA_FLOW_OUTPUT_DIR'])/'smoke.json';"
                "p.parent.mkdir(parents=True,exist_ok=True);p.write_text(chr(123)+chr(125));"
                "print('FAST_GATE_PASS')"
            )
            text = text.replace(
                "[workflow.stages]\n",
                "[workflow.stages.app]\nkind = \"build\"\ninputs = [\"src/app.c\"]\n"
                "outputs = [\"build/fpga-flow/app.txt\"]\n"
                f"command = [{json.dumps(sys.executable)}, \"-c\", {json.dumps(app_command)}]\n\n"
                "[workflow.stages.smoke]\nkind = \"test\"\nneeds = [\"app\"]\n"
                "inputs = [\"tests/smoke.py\"]\noutputs = [\"build/fpga-flow/smoke.json\"]\n"
                f"command = [{json.dumps(sys.executable)}, \"-c\", {json.dumps(smoke_command)}]\n"
                "success_markers = [\"FAST_GATE_PASS\"]\n",
                1,
            )
            text = text.replace(
                "[workflow.suites]\n",
                "[workflow.suites]\nfast = [\"smoke\"]\n",
                1,
            )
            text = text.replace(
                "[iteration.rules]\n",
                "[iteration.rules.app_change]\npaths = [\"src/app.c\"]\nstages = [\"app\"]\nsuites = [\"fast\"]\nfunctional = true\n",
                1,
            )
            manifest.write_text(text, encoding="utf-8")
            with patch.dict(os.environ, {"FPGA_FLOW_STATE_ROOT": str(root / "state")}):
                engine = FlowEngine(load_profile(manifest))
                journal = TaskJournal(engine.profile.state_dir)
                task = journal.create("Change the app", root, project_id="iteration-demo")
                plan = plan_iteration(engine, changed_paths=["src/app.c"], task_id=task["task_id"])
                self.assertEqual(plan["status"], "ready")
                self.assertEqual(plan["build_stages"], ["app"])
                self.assertEqual(plan["validation_suites"], ["fast"])
                result = execute_iteration_plan(engine, plan["plan_id"])
                task_record = journal.read(task["task_id"])
            self.assertEqual(result["status"], "passed")
            self.assertGreaterEqual(len(result["run_ids"]), 2)
            self.assertEqual(len(result["validation_results"]), 1)
            self.assertEqual(task_record["acceptance"][-1]["status"], "passed")
            self.assertEqual(task_record["run_ids"], result["run_ids"])


if __name__ == "__main__":
    unittest.main()
