from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from fpga_flow.intake import (
    apply_manifest_write,
    inspect_project,
    preview_manifest_write,
    project_manifest_template,
)


class IntakeTests(unittest.TestCase):
    def test_ip_repository_identifies_declaring_xpr(self):
        from hashlib import sha256
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xpr = root / "audit.xpr"
            xpr.write_text('<Project><Configuration><Option Name="IPRepoPath" '
                           'Val="$PPRDIR/ip"/></Configuration></Project>')
            (root / "ip").mkdir()
            (root / "ip/component.xml").write_text("<component/>")
            entry, = inspect_project(root)["summary"]["ip_repositories"]
            self.assertEqual(entry["source"], "audit.xpr")
            self.assertEqual(entry["sha256"], sha256(xpr.read_bytes()).hexdigest())
            self.assertEqual(entry["parser"], "xpr_ip_repository_path_scan")

    def test_directory_intake_keeps_project_and_parent_git_roots_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            project = parent / "Project"
            (project / "Vivado").mkdir(parents=True)
            (project / "src").mkdir()
            (project / "Vitis-HLS").mkdir()
            (project / ".fpga-flow-import-old").mkdir()
            (project / ".fpga-flow-import-old" / "helper.tcl").write_text("set_top should_not_be_scanned", encoding="utf-8")
            (project / ".vivado-ai").mkdir()
            (project / ".vivado-ai" / "init.tcl").write_text("create_project temp", encoding="utf-8")
            (project / "scripts" / "vivado").mkdir(parents=True)
            (project / "scripts" / "vivado" / "check_top.tcl").write_text("set_top design_top", encoding="utf-8")
            (project / "third-party" / "lvgl" / "src" / "test").mkdir(parents=True)
            (project / "third-party" / "lvgl" / "src" / "test" / "lv_test.h").write_text("#pragma once\n", encoding="utf-8")
            (project / "generated" / "demo.gen" / "sources_1" / "sim").mkdir(parents=True)
            (project / "generated" / "demo.gen" / "sources_1" / "sim" / "tb_generated.sv").write_text("module tb_generated; endmodule\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(parent), "init", "-q"], check=True)
            (project / "Vivado" / "Demo.xpr").write_text(
                '<?xml version="1.0"?><!-- Product Version: Vivado v2018.2 -->'
                '<Project><Option Name="Part" Val="xc7z020clg400-1"/>'
                '<Option Name="BoardPart" Val="digilent:zybo:1.0"/>'
                '<FileSet Name="sources_1" Type="DesignSrcs"><File Path="$PPRDIR/../src/top.sv"/></FileSet></Project>',
                encoding="utf-8",
            )
            (project / "src" / "top.sv").write_text("module top; endmodule\\n", encoding="utf-8")
            (project / "Vitis-HLS" / "top.cpp").write_text(
                '#include "ap_int.h"\\nvoid top() { /* #pragma HLS PIPELINE */ }\\n', encoding="utf-8"
            )
            report = inspect_project(project)

            self.assertEqual(report["vcs"]["root"], str(parent.resolve()))
            self.assertFalse(report["vcs"]["project_is_repository_root"])
            self.assertFalse(report["vcs"]["project_has_tracked_files"])
            self.assertEqual(report["summary"]["vivado_version"], "2018.2")
            self.assertEqual(report["summary"]["part"], "xc7z020clg400-1")
            self.assertIn("vitis_hls", {item["id"] for item in report["candidate_workflows"]})
            self.assertEqual(report["summary"]["hls_build_configs"], [])
            self.assertIn("hls_build_config_missing", {item["id"] for item in report["gaps"]})
            self.assertNotIn("scripts/vivado/check_top.tcl", report["summary"]["hls_build_configs"])
            self.assertNotIn("third-party/lvgl/src/test/lv_test.h", report["summary"]["test_sources"])
            self.assertNotIn("generated/demo.gen/sources_1/sim/tb_generated.sv", report["summary"]["test_sources"])
            skipped = {item["path"] for item in report["skipped_paths"]}
            self.assertIn(".fpga-flow-import-old", skipped)
            self.assertIn(".vivado-ai", skipped)
            self.assertEqual(report["scripts_executed"], False)
            self.assertTrue(any(item["status"] == "present" for item in report["evidence"]["xpr_references"]))
            evidence = report["evidence"]["xpr_references"][0]
            self.assertTrue(evidence["sha256"])
            self.assertTrue(evidence["parser"])
            self.assertTrue(evidence["confidence"])

    def test_zip_intake_detects_legacy_sdk_and_missing_hdf_and_elf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = Path(temporary) / "legacy.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("README.md", "Vivado 2018.2 and Xilinx SDK\\nExport Hardware to HDF.\\n")
                archive.writestr("vivado/legacy.xpr", '<!-- Product Version: Vivado v2018.2 -->\n<Project><Option Name="Part" Val="xc7z020clg400-1"/></Project>')
                archive.writestr("sdk_appsrc/main.c", '#include "xparameters.h"\n')
                archive.writestr("vivado/legacy.runs/impl_1/legacy.bit", b"bitstream")
                archive.writestr("vivado/legacy.runs/impl_1/legacy_routed.dcp", b"checkpoint")
                archive.writestr("vivado/legacy.runs/impl_1/system_wrapper.sysdef", b"system definition")
            report = inspect_project(archive_path)

            self.assertEqual(report["summary"]["vivado_version"], "2018.2")
            self.assertIn("legacy_xilinx_sdk", {item["id"] for item in report["candidate_workflows"]})
            self.assertEqual(len(report["summary"]["artifacts"]["bit"]), 1)
            self.assertEqual(len(report["summary"]["artifacts"]["dcp"]), 1)
            gap_ids = {item["id"] for item in report["gaps"]}
            self.assertIn("sdk_hardware_export_missing", gap_ids)
            self.assertIn("software_binary_missing", gap_ids)
            options = {item["id"]: item for item in report["migration_options"]}
            self.assertEqual(options["reproduce_original_legacy_sdk"]["status"], "blocked_missing_artifacts")
            self.assertIn("SDK ELF", options["reproduce_original_legacy_sdk"]["missing_artifacts"])
            self.assertEqual(options["reproduce_original_legacy_sdk"]["host_toolchain_assessment"]["status"],
                             "not_probed_during_read_only_intake")
            self.assertTrue(options["reproduce_original_legacy_sdk"]["evidence"][0]["sha256"])
            self.assertEqual(options["migrate_to_modern_vitis"]["status"],
                             "proposal_requires_hardware_rebuild_and_revalidation")
            self.assertFalse(options["migrate_to_modern_vitis"]["commands_executed"])

    def test_zip_slip_path_is_reported_without_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = Path(temporary) / "unsafe.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("../outside.txt", "must not escape")
                archive.writestr("README.md", "Project notes")
            report = inspect_project(archive_path)

            self.assertEqual(report["skipped_paths"][0]["reason"], "unsafe_archive_path")
            self.assertFalse((Path(temporary).parent / "outside.txt").exists())

    def test_manifest_preview_apply_backup_and_stale_hash_protection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            state = Path(temporary) / "state"
            root.mkdir()
            report = {"project_root": str(root), "intake_id": "sample",
                      "summary": {"project_type": "directory", "vivado_version": "2025.2",
                                  "part": "xc7z020clg400-1"}}
            first = project_manifest_template(report)
            preview = preview_manifest_write(root, first)
            self.assertTrue(preview["write_required"])
            applied = apply_manifest_write(root, first, state_dir=state)
            self.assertEqual(applied["status"], "written")
            changed = first.replace('version = "0.1.0"', 'version = "0.2.0"')
            with self.assertRaisesRegex(ValueError, "requires the current SHA-256"):
                apply_manifest_write(root, changed, state_dir=state)
            original_hash = preview_manifest_write(root, changed)["current_sha256"]
            updated = apply_manifest_write(root, changed, state_dir=state,
                                           expected_sha256=original_hash)
            self.assertEqual(updated["status"], "written")
            self.assertTrue(Path(updated["backup"]).is_file())
            with self.assertRaisesRegex(ValueError, "changed after preview"):
                apply_manifest_write(root, first, state_dir=state, expected_sha256="stale")

    def test_xsa_metadata_is_read_without_executing_archive_contents(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            platform = BytesIO()
            with zipfile.ZipFile(platform, "w") as nested:
                nested.writestr("xsa.json", json.dumps({
                    "boardId": "zybo-z7-20",
                    "topModuleName": "Top_wrapper",
                    "devices": [{"part": {"name": "xc7z020clg400-1"}}],
                    "files": [{"name": "system.bit"}],
                }))
                nested.writestr("system.bit", b"bit")
            (root / "design.xsa").write_bytes(platform.getvalue())
            report = inspect_project(root)
            metadata = report["summary"]["platform_metadata"][0]["metadata"]
            self.assertEqual(metadata["board_id"], "zybo-z7-20")
            self.assertEqual(metadata["part"], "xc7z020clg400-1")
            self.assertFalse(report["scripts_executed"])


    def test_empty_unified_manifest_is_reported_as_needs_configuration(self) -> None:
        from fpga_flow.config import load_profile
        from fpga_flow.engine import FlowEngine
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / "fpga-project.toml"
            manifest.write_text(project_manifest_template({
                "project_root": str(root), "intake_id": "intake-1",
                "summary": {"project_type": "directory"},
            }), encoding="utf-8")
            engine = FlowEngine(load_profile(manifest))
            result = engine.plan()
            self.assertEqual(result["status"], "needs-configuration")
            self.assertEqual(result["blockers"][0]["code"], "workflow_stages_missing")

    def test_unified_schema_is_packaged_and_unknown_outer_keys_are_rejected(self) -> None:
        from fpga_flow.project import ProjectError, normalize_unified_manifest
        schema_path = Path(__file__).parents[1] / "src" / "fpga_flow" / "schema" / "fpga-project-v2.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["schema_version"]["const"], 2)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / "fpga-project.toml"
            manifest.write_text(project_manifest_template({
                "project_root": str(root), "intake_id": "schema-test", "summary": {"project_type": "directory"},
            }), encoding="utf-8")
            import tomllib
            outer = tomllib.loads(manifest.read_text(encoding="utf-8"))
            outer["silently_ignored"] = True
            with self.assertRaisesRegex(ProjectError, "unsupported keys"):
                normalize_unified_manifest(manifest, outer)

    def test_unified_manifest_loads_project_owned_custom_stages(self) -> None:
        from fpga_flow.config import load_profile
        from fpga_flow.engine import FlowEngine
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "src" / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
            manifest = root / "fpga-project.toml"
            text = project_manifest_template({
                "project_root": str(root), "intake_id": "intake-2",
                "summary": {"project_type": "directory"},
            }, project_id="demo-project")
            text = text.replace(
                "[workflow.stages]\n",
                "[workflow.stages.app]\nkind = \"build\"\ninputs = [\"src/main.c\"]\n"
                "outputs = [\"build/fpga-flow/app.elf\"]\ncommand = [\"python\", \"-c\", \"pass\"]\n",
                1,
            )
            manifest.write_text(text, encoding="utf-8")
            profile = load_profile(manifest)
            plan = FlowEngine(profile).plan(stage="app")
            self.assertEqual(profile.project_id, "demo-project")
            self.assertEqual(profile.project_manifest_schema_version, 2)
            self.assertEqual([row["stage"] for row in plan["stages"]], ["app"])
            self.assertEqual(plan["stages"][0]["action"], "run")
            self.assertEqual(profile.project_descriptor.workflow["stages"]["app"]["inputs"], ["src/main.c"])


if __name__ == "__main__":
    unittest.main()
