from __future__ import annotations

from pathlib import Path
import tomllib
import unittest

from fpga_flow.config import load_profile


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = (
    "examples/zynq7000-rtl-ps/flow.toml",
    "examples/zynq7000-hls-ps/flow.toml",
)


class ZynqExampleTests(unittest.TestCase):
    def test_examples_use_vitis_python_platform_and_ninja_app_stages(self) -> None:
        for relative in EXAMPLES:
            with self.subTest(example=relative):
                profile = load_profile(ROOT / relative)
                self.assertNotIn("xsct", profile.toolchains)
                self.assertIn("python", profile.toolchains)
                self.assertIn("vitis", profile.toolchains)

                platform = profile.stages["platform"]
                app = profile.stages["app"]
                self.assertEqual(platform.command[:2], ("vitis", "-s"))
                self.assertEqual(app.command[0], "python3.15")
                self.assertEqual(platform.cwd, profile.root / "out")
                self.assertEqual(app.cwd, profile.root / "out")

                builder = profile.root / "scripts" / "build_ps.py"
                source = builder.read_text(encoding="utf-8")
                compile(source, str(builder), "exec")
                self.assertIn("create_platform_component", source)
                self.assertIn("cmake", source)
                self.assertIn("--build", source)

    def test_builtin_zynq_profile_selects_only_xsdb_for_jtag(self) -> None:
        path = ROOT / "src" / "fpga_flow" / "profiles" / "zynq7000-vitis.toml"
        profile = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("xsct", profile["toolchains"])
        self.assertEqual(profile["stages"]["deploy_jtag"]["toolchains"], ["xsdb"])

    def test_rtl_example_jtag_stage_requires_xsdb(self) -> None:
        profile = load_profile(ROOT / EXAMPLES[0])
        self.assertEqual(profile.stages["deploy_jtag"].toolchains, ("xsdb",))


if __name__ == "__main__":
    unittest.main()
