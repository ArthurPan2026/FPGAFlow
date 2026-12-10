from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fpga_flow.amd_deploy import (
    DeployCommandError,
    build_qspi_program_argv,
    parse_program_flash_targets,
    program_flash_query_argv,
    render_zynq_jtag_program_tcl,
    render_zynq_jtag_probe_tcl,
    select_unique_flash_target,
)
from fpga_flow.providers.amd import _qspi_server_url


class AmdDeployHelpersTests(unittest.TestCase):
    def test_qspi_uses_the_shared_hw_server_url_when_no_specific_url_is_set(self) -> None:
        self.assertEqual(_qspi_server_url({"hw_server_url": "tcp:127.0.0.1:3121"}),
                         "tcp:127.0.0.1:3121")
        self.assertEqual(_qspi_server_url({"server_url": "tcp:other:3121",
                                           "hw_server_url": "tcp:127.0.0.1:3121"}),
                         "tcp:other:3121")
        self.assertEqual(_qspi_server_url({"hw_server_url": "  "}), "")

    def test_program_flash_targets_parse_and_profile_selects_exactly_one(self) -> None:
        targets = parse_program_flash_targets(
            "2 jsn-Board A-4ba00477-0 (name arm_dap idcode 4ba00477)\n"
            "3 jsn-Board A-23727093-0 (name xc7z020 idcode 23727093)\n"
        )
        selected = select_unique_flash_target(targets, device_name="arm_dap", target_name_contains="Board A")
        self.assertEqual(selected["id"], "2")
        self.assertEqual(selected["idcode"], "4ba00477")
        with self.assertRaises(DeployCommandError):
            select_unique_flash_target(targets, device_name="missing")

    def test_target_query_argv_preserves_server_url_as_one_argument(self) -> None:
        argv = program_flash_query_argv("C:/AMD Tools/Vitis/program_flash.bat", "tcp:127.0.0.1:3121")
        self.assertEqual(argv[0], "C:/AMD Tools/Vitis/program_flash.bat")
        self.assertEqual(argv[-1], "tcp:127.0.0.1:3121")

    def test_qspi_command_defaults_to_programming_without_readback(self) -> None:
        argv = build_qspi_program_argv(
            "program_flash", "out/BOOT.BIN", "out/fsbl.elf",
            flash_type="qspi-x4-single", offset=0x400000,
            target_name="board serial 123", server_url="tcp:localhost:3121",
        )
        self.assertIn("-blank_check", argv)
        self.assertNotIn("-verify", argv)
        self.assertNotIn("-erase_all", argv)
        self.assertEqual(argv[argv.index("-offset") + 1], str(0x400000))
        self.assertEqual(argv[argv.index("-target_name") + 1], "board serial 123")
        verified = build_qspi_program_argv(
            "program_flash", "out/BOOT.BIN", "out/fsbl.elf",
            flash_type="qspi-x4-single", offset=0,
            target_name="board", server_url="tcp:localhost:3121", verify=True,
        )
        self.assertIn("-verify", verified)
        with self.assertRaises(DeployCommandError):
            build_qspi_program_argv("p", "b", "f", flash_type="qspi", offset=-1,
                                    target_name="board", server_url="tcp:localhost:3121")

    def test_jtag_preflight_script_only_queries_targets(self) -> None:
        script = render_zynq_jtag_probe_tcl(
            hw_server_url="tcp:localhost:3121", ps_target_pattern="APU",
            pl_target_pattern="xc7z020*", cpu_target_pattern="ARM Cortex-A9*",
        )
        self.assertIn("connect -url", script)
        self.assertIn("PREFLIGHT_TARGET_OK", script)
        self.assertIn("PREFLIGHT_READ_ONLY", script)
        self.assertNotIn("rst -", script)
        self.assertNotIn("fpga ", script)
        self.assertNotIn("dow ", script)

    def test_jtag_script_is_profile_parameterized_and_quotes_paths_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for filename in ("design image.bit", "ps init.tcl", "app image.elf"):
                (root / filename).write_bytes(b"x")
            script = render_zynq_jtag_program_tcl(
                root / "design image.bit", root / "ps init.tcl", root / "app image.elf",
                hw_server_url="tcp:localhost:3121", run_ms=250,
                ps_target_pattern="PSU", pl_target_pattern="xczu*",
                cpu_target_pattern="APU*", ps_init_commands=("psu_init", "psu_post_config"),
                jtag_frequency_hz=30_000_000,
                jtag_cable_pattern="Digilent Zybo Z7*",
                dow_bypass_cache_sync=True,
            )
            self.assertIn("select_unique_target $pl_target_pattern PL", script)
            self.assertIn('set ps_target_pattern "PSU"', script)
            self.assertIn("psu_post_config", script)
            self.assertIn("APP_ELF_DOWNLOADED", script)
            self.assertIn("恰好匹配一个目标", script)
            self.assertIn("design image.bit", script)
            self.assertIn("set jtag_frequency_hz 30000000", script)
            self.assertIn('set jtag_cable_pattern "Digilent Zybo Z7*"', script)
            self.assertIn("jtag frequency $jtag_frequency_hz", script)
            self.assertIn("log_jtag_phase fpga_config $phase_start_ms", script)
            self.assertIn("log_jtag_phase elf_download $phase_start_ms", script)
            self.assertIn("dow -bypass-cache-sync $elf_file", script)
        with self.assertRaises(DeployCommandError):
            render_zynq_jtag_program_tcl("missing.bit", "missing.tcl", "missing.elf",
                                         hw_server_url="tcp:localhost:3121")

    def test_jtag_frequency_requires_unique_cable_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for filename in ("design.bit", "ps_init.tcl", "app.elf"):
                (root / filename).write_bytes(b"x")
            with self.assertRaises(DeployCommandError):
                render_zynq_jtag_program_tcl(
                    root / "design.bit", root / "ps_init.tcl", root / "app.elf",
                    hw_server_url="tcp:localhost:3121", jtag_frequency_hz=30_000_000,
                )


if __name__ == "__main__":
    unittest.main()
