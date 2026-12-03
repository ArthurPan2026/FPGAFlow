from __future__ import annotations

from pathlib import Path
import tempfile
import tomllib
import unittest

from fpga_flow.config import load_profile
from fpga_flow.config_migration import apply_legacy_config_migration, convert_legacy_config


LEGACY_FLOW = '''schema_version = 1
[project]
name = "legacy-demo"
description = "Old two-file FPGAFlow profile"
[flow]
output_dir = "build/fpga-flow"
default_target = "board"
[toolchains.python]
command = ["python3"]
version_args = ["--version"]
[targets.board]
part = "xc7z020clg400-1"
[stages.host]
kind = "build"
inputs = ["src/main.c"]
outputs = ["build/fpga-flow/out.txt"]
command = ["python3", "-c", "print('ok')"]
toolchains = ["python"]
[stages.smoke]
kind = "test"
needs = ["host"]
inputs = ["tests/test_main.py"]
outputs = ["build/fpga-flow/smoke.json"]
command = ["python3", "tests/test_main.py"]
toolchains = ["python"]
success_markers = ["PASS"]
[suites]
smoke = ["smoke"]
'''


class ConfigMigrationTests(unittest.TestCase):
    def test_legacy_profile_converts_into_one_unified_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "src/main.c").write_text("int main(void) { return 0; }\\n", encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests/test_main.py").write_text("print('PASS')\\n", encoding="utf-8")
            source = root / "fpga-flow.toml"
            source.write_text(LEGACY_FLOW, encoding="utf-8")

            proposal = convert_legacy_config(source)
            manifest = tomllib.loads(proposal["manifest"])
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["project"]["id"], "legacy-demo")
            self.assertEqual(manifest["workflow"]["stages"]["host"]["command"][0], "python3")
            self.assertEqual(manifest["release"]["required_suites"], ["smoke"])
            self.assertEqual(proposal["status"], "ready")
            self.assertEqual(proposal["migration_report"]["unmapped_fields"], [])
            self.assertIn("stages", proposal["migration_report"]["field_map"])
            target = root / "fpga-project.toml"
            target.write_text(proposal["manifest"], encoding="utf-8")
            loaded = load_profile(target)
            self.assertEqual(loaded.project_id, "legacy-demo")
            self.assertEqual(set(loaded.stages), {"host", "smoke"})
            self.assertEqual(loaded.project_manifest_schema_version, 2)

    def test_plan_approval_rejects_path_traversal_ids(self) -> None:
        from fpga_flow.approvals import ApprovalError, issue_plan_approval
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ApprovalError, "Invalid plan id"):
                issue_plan_approval(temporary, "../../outside", "AUTHORIZE ../../outside")

    def test_unmapped_legacy_field_is_reported_and_blocks_apply(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "fpga-flow.toml"
            source.write_text(LEGACY_FLOW + "\n[unknown_extension]\nvalue = true\n", encoding="utf-8")
            proposal = convert_legacy_config(source)
            self.assertEqual(proposal["status"], "needs-mapping")
            self.assertIn("unknown_extension", proposal["migration_report"]["unmapped_fields"])
            result = apply_legacy_config_migration(source, root / "state")
            self.assertEqual(result["status"], "needs-mapping")
            self.assertTrue(source.is_file())
            self.assertFalse((root / "fpga-project.toml").exists())

    def test_apply_archives_legacy_config_and_keeps_a_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "fpga-flow.toml"
            source.write_text(LEGACY_FLOW, encoding="utf-8")
            state = root / "state"
            result = apply_legacy_config_migration(source, state)
            self.assertTrue((root / "fpga-project.toml").is_file())
            self.assertFalse(source.exists())
            self.assertTrue(Path(result["archived_source"]).is_file())
            self.assertIsNone(result["backup"])
            self.assertEqual(result["status"], "migrated")
            self.assertTrue(Path(result["migration_report_path"]).is_file())
            self.assertEqual(result["migration_report"]["unmapped_fields"], [])


if __name__ == "__main__":
    unittest.main()
