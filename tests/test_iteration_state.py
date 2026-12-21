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
                def declare(engine):
                    from fpga_flow.iteration import _review_inputs
                    reviewed = _review_inputs(engine.profile, engine.profile.stages)
                    (root/"verification.json").write_text(json.dumps({"version":1,"stages":{
                        k:dict(action="host" if k=="smoke" else "software",
                               reserve_mib=128, contract=v["contract"]) for k,v in reviewed.items()}}))
                declare(engine)
                journal = TaskJournal(engine.profile.state_dir)
                task = journal.create("Change the app", root, project_id="iteration-demo")
                plan = plan_iteration(engine, changed_paths=["src/app.c"], task_id=task["task_id"])
                self.assertEqual(plan["status"], "ready")
                self.assertEqual([n["stage"] for n in plan["nodes"]], ["app","smoke"])
                self.assertEqual(plan["validation_suites"], ["fast"])
                result = execute_iteration_plan(engine, plan["plan_id"])
                task_record = journal.read(task["task_id"])
                self.assertEqual(plan["nodes"][1]["needs"], ["stage/app"])
                cached = plan_iteration(engine, changed_paths=["src/app.c"])
                self.assertTrue(all(n["reuse_only"] for n in cached["nodes"]))
                from fpga_flow.engine import FlowError
                from fpga_flow.iteration import IterationError
                next(root.glob("build/**/app.txt")).unlink()
                with patch.object(engine, "_dispatch") as dispatch, self.assertRaises(FlowError):
                    execute_iteration_plan(engine, cached["plan_id"])
                dispatch.assert_not_called()

                manifest.write_text(text.replace('needs = ["app"]', 'needs = []'), encoding="utf-8")
                engine = FlowEngine(load_profile(manifest))
                declare(engine)
                early = plan_iteration(engine, changed_paths=["src/app.c"])
                self.assertTrue(all(not n["needs"] for n in early["nodes"]))
                with patch.object(engine, "_execute_schedule", side_effect=ValueError("short test failed")) as schedule, \
                        self.assertRaisesRegex(ValueError, "short test"):
                    execute_iteration_plan(engine, early["plan_id"])
                self.assertEqual(schedule.call_count, 1)
                self.assertEqual(schedule.call_args.args[1], ["smoke"])
                early["limits"]["max_implementations"] = 1
                path = engine.profile.state_dir / "plans" / (early["plan_id"] + ".json")
                path.write_text(json.dumps(early))
                with self.assertRaisesRegex(IterationError, "decisions"):
                    execute_iteration_plan(engine, early["plan_id"])
                with patch("fpga_flow.engine.inventory_toml", side_effect=ValueError("broken inventory")), \
                        patch.object(engine, "_dispatch") as dispatch, self.assertRaises(FlowError) as error:
                    engine.build("app", force=True)
                self.assertEqual(error.exception.code, "FLOW-PROJECT-INVENTORY")
                dispatch.assert_not_called()
            self.assertEqual(result["status"], "passed")
            self.assertGreaterEqual(len(result["run_ids"]), 2)
            self.assertEqual(result["results"]["stage/smoke"]["status"], "passed")
            self.assertEqual(task_record["acceptance"][-1]["status"], "passed")
            self.assertEqual(task_record["run_ids"], result["run_ids"])


if __name__ == "__main__":
    unittest.main()
