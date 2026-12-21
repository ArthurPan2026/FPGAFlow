"""Exercise the installed IP templates without requiring a Vivado license."""

import hashlib
import os
from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

from fpga_flow.bundle import artifact_producers
from fpga_flow.config import load_profile
from fpga_flow.engine import FlowEngine, FlowError
from fpga_flow.ip_review import review
from fpga_flow.ip_scaffold import TEMPLATES, initialize


class ScaffoldTests(unittest.TestCase):
    def test_cli_init_uses_a_sibling_git_repository(self):
        from contextlib import chdir
        from fpga_flow.cli import build_parser
        from fpga_flow.ip_lifecycle import execute
        tools = self.base / "FPGAFlow"
        subdir = tools / "src/fpga_flow"
        subdir.mkdir(parents=True)
        (subdir / "cli.py").touch()
        destination = self.base / "Bridge"
        argv = ["ip", "init", "Bridge", "--template", TEMPLATES[0]]
        with chdir(subdir):
            preview = execute(build_parser().parse_args(argv))
            self.assertEqual(Path(preview["root"]), destination)
            self.assertTrue(preview["git"]["initialize"])
            self.assertFalse(destination.exists())
            with self.assertRaisesRegex(ValueError, "separate repository"):
                execute(build_parser().parse_args(argv + ["--root", str(tools / "build/demo"), "--apply"]))
            self.assertFalse((tools / "build").exists())
            created = execute(build_parser().parse_args(argv + ["--apply"]))
        self.assertEqual(preview["files"], created["files"])
        def git(*args):
            return subprocess.check_output(["git", "-C", str(destination), *args], text=True).strip()
        for source in ("docs/interface.drawio", "docs/figures/timing.json"):
            self.assertEqual(git("check-attr", "eol", "--", source), f"{source}: eol: lf")
        self.assertTrue(Path(git("rev-parse", "--show-toplevel")).samefile(destination))
        self.assertEqual(git("symbolic-ref", "--short", "HEAD"), "main")
        self.assertFalse(git("remote"))
        self.assertFalse(git("ls-files"))
        (destination / "build").mkdir()
        (destination / "build/result.bit").touch()
        self.assertEqual(git("check-ignore", "build/result.bit"), "build/result.bit")
        with chdir(destination / "rtl"):
            other = execute(build_parser().parse_args(["ip", "init", "Other", "--template", TEMPLATES[1]]))
            self.assertEqual(Path(other["root"]), self.base / "Other")

    def test_cli_init_rejects_nested_or_redirected_git_metadata(self):
        from fpga_flow.ip_scaffold import project_destination
        existing = self.base / "Source"
        existing.mkdir()
        (existing / ".git").write_text("gitdir: elsewhere")
        with self.assertRaises(ValueError):
            project_destination(self.base, "New", existing / "New")
        self.assertEqual(project_destination(self.base, "New"), self.base / "New")
        with patch.object(subprocess, "run", side_effect=FileNotFoundError("no git")):
            with self.assertRaisesRegex(ValueError, "Cannot initialize Git"):
                initialize(self.base / "New", "New", TEMPLATES[0], apply=True, git_init=True)
        self.assertFalse((self.base / "New").exists())

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        environment = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base / "state")})
        environment.start()
        self.addCleanup(environment.stop)

    def test_templates_preview_creation_contract_and_host_validation(self):
        self.assertEqual(set(TEMPLATES), {"axis-async-bridge", "axi4-lite-peripheral"})
        for template in TEMPLATES:
            with self.subTest(template=template):
                root = self.base / "IP Projects" / template
                preview = initialize(root, "Demo_01", template)
                self.assertFalse(root.exists())
                self.assertEqual(preview["status"], "preview")
                created = initialize(root, "Demo_01", template, apply=True)
                self.assertEqual(created["status"], "created")
                self.assertEqual(created["files"], preview["files"])
                self.assertEqual(preview["files"], {
                    path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in root.rglob("*") if path.is_file()
                })
                manifest = root / "fpga-project.toml"
                project = tomllib.loads(manifest.read_text(encoding="utf-8"))
                self.assertEqual(project["ip"]["template"], template)
                self.assertEqual(project["delivery"]["preset"], "ip-standard")
                self.assertEqual((root / "FPGAFlow-LICENSE.txt").read_text(encoding="utf-8"),
                                 (Path(__file__).parents[1] / "LICENSE").read_text(encoding="utf-8"))
                self.assertIn("FPGAFlow-NOTICES.txt", project["workflow"]["stages"]["package"]["inputs"])
                self.assertEqual(review(root, project)["findings"], [])
                profile = load_profile(manifest)
                self.assertEqual(artifact_producers(profile), {"vivado_ip": "package"})
                self.assertEqual(profile.stages["package"].needs, ("route",))
                self.assertEqual(profile.stages["route"].needs, ("sim",))
                self.assertEqual(profile.stages["sim"].needs, ("host",))
                self.assertEqual(set(profile.release_policy["required_suites"]), {"host", "sim"})
                engine = FlowEngine(profile)
                self.assertEqual(engine.validate(suite="host")["status"], "succeeded")
                design = root / "contracts/design.toml"
                text = design.read_text(encoding="utf-8")
                design.write_text(text.replace("100000000", "99000000"), encoding="utf-8")
                with self.assertRaises(FlowError):
                    engine.validate(suite="host")

    def test_no_overwrite_or_untrusted_input(self):
        destination = self.base / "demo"
        for name in ("", "../escape", "$evil", "a/b", "bad-name", "A\n", "1", "a" * 49, "com2"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                initialize(destination, name, TEMPLATES[0], apply=True)
        with self.assertRaises(ValueError):
            initialize(destination, "Demo", "../other", apply=True)
        with self.assertRaises(ValueError):
            initialize(destination, "Demo", TEMPLATES[1], apply="false")
        self.assertFalse(destination.exists())
        destination.mkdir()
        existing = destination / "README.md"
        existing.write_bytes(b"preserve")
        with self.assertRaises(ValueError):
            initialize(destination, "Demo", TEMPLATES[1], apply=True)
        self.assertEqual(existing.read_bytes(), b"preserve")
        self.assertEqual(list(destination.iterdir()), [existing])

    def test_rejects_linked_parent(self):
        alias = self.base / "alias"
        target = self.base / "existing"
        target.mkdir()
        try:
            alias.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Symlink creation unavailable: {exc}")
        with self.assertRaises(ValueError):
            initialize(alias / "child", "Demo", TEMPLATES[0], apply=True)
        self.assertFalse((target / "child").exists())

    def test_rolls_back_created_files_on_interrupted_write(self):
        root = self.base / "created"
        original = Path.open

        def interrupted(path, *args, **kwargs):
            if path == root / "tests/tb.sv":
                raise OSError("interrupted")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", interrupted), self.assertRaisesRegex(OSError, "interrupted"):
            initialize(root, "Demo", TEMPLATES[0], apply=True)
        self.assertFalse(root.exists())

    def test_ooc_report_gates_fail_closed(self):
        root = self.base / "reports"
        initialize(root, "Demo", TEMPLATES[0], apply=True)
        parser = runpy.run_path(str(root / "tools/run.py"))["ooc_metrics"]
        checks = ("no_clock", "constant_clock", "pulse_width_clock", "unconstrained_internal_endpoints",
                  "multiple_clock", "generated_clocks", "loops", "latch_loops")
        reports = {
            "checks": "\n".join(f"checking {key} (0)" for key in checks),
            "route_status": "# of routable nets.. : 12 :\n# of fully routed nets.. : 12 :\n"
                            "# of nets with routing errors.. : 0 :",
            "timing": "WNS(ns) Other TPWS Total Endpoints\n---  ---\n1 0 0 2 0.1 0 0 3 1 0 0 3\n",
            "cdc": "CDC-3  Info   2  synchronized\n" + "\n".join(
                "  1 CDC-3 Info synchronized 3 False Path "
                f"queue/gnuram_async_fifo.xpm_fifo_base_inst/xpm_fifo_rst_inst/gen_rst_ic.fifo_{a}_rst_ic_reg/C "
                f"queue/gnuram_async_fifo.xpm_fifo_base_inst/xpm_fifo_rst_inst/gen_rst_ic.{b}_inst/syncstages_ff_reg[0]/D"
                for a, b in (("rd", "rrst_wr"), ("wr", "wrst_rd"))),
            "skew": "\n".join(f"gen_cdc_pntr.{d}_pntr_cdc_inst Slack (MET) : 1.200ns" for d in ("rd", "wr")),
        }
        for key, text in reports.items():
            (root / (key + ".rpt")).write_text(text)
        self.assertEqual(parser(root, True)["whs_ns"], 0.1)
        for key, before, after in (("checks", "no_clock (0)", "no_clock (1)"),
                                   ("route_status", "routable nets.. : 12", "routable nets.. : 13"),
                                   ("timing", "0 0 3", "0 1 3"),
                                   ("timing", "0.1 0 0 3", "-0.1 0 0 3"),
                                   ("timing", "0.1 0 0 3", "inf 0 0 3"),
                                   ("cdc", "wrst_rd", "unexpected"), ("cdc", "Info", "Critical"),
                                   ("skew", "(MET)", "(VIOLATED)")):
            with self.subTest(report=key, fault=after):
                path = root / (key + ".rpt")
                path.write_text(reports[key].replace(before, after))
                with self.assertRaises(ValueError):
                    parser(root, True)
                path.write_text(reports[key])

    def test_runner_rejects_simulator_error_even_when_bench_prints_pass(self):
        root = self.base / "demo"
        initialize(root, "Demo", TEMPLATES[0], apply=True)
        run = runpy.run_path(str(root / "tools/run.py"))["run"]
        for output in (b"Error: [XPM_FIFO_RESET S-1] reset ignored\nRTL_TEST_PASS\n",
                       b"Fatal: timeout\nRTL_TEST_PASS\n", b"# puts RTL_TEST_PASS\n"):
            with self.subTest(output=output), patch.object(
                subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)
            ), self.assertRaises(RuntimeError):
                run(root, root / "sim.log", ["xsim"], "RTL_TEST_PASS")
