"""IP acceptance and delivery against real run workspaces with small host producers."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile

from fpga_flow.engine import FlowEngine, FlowError
from fpga_flow.ip_lifecycle import acceptance
from fpga_flow.ip_scaffold import initialize
from fpga_flow.ip_verify import verify
from fpga_flow.release_v1 import plan_release, execute_release_plan


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        initialize(self.root, "bridge", "axis-async-bridge", apply=True)
        self.config = self.root / "fpga-project.toml"
        prefix = self.config.read_text().split("[delivery]")[0]
        self.base = prefix + r"""
[release]
required_suites = ["tests"]

[workflow.suites]
tests = ["sim"]

[workflow.stages.sim]
kind = "test"
inputs = ["rtl/top.v", "check.py"]
command = ["@python@", "check.py", "{out_dir}"]
outputs = ["build/fpga-flow/check.json"]

[workflow.stages.package]
kind = "build"
needs = ["sim"]
inputs = ["rtl/top.v", "pack.py"]
command = ["@python@", "pack.py", "{out_dir}"]
outputs = ["build/fpga-flow/ip.zip"]

[[ip.acceptance.metrics]]
stage = "sim"
report = "build/fpga-flow/check.json"
key = "covered"
min = 2
""".replace("@python@", Path(sys.executable).as_posix())
        self.config.write_text(self.base)
        self.check('{"covered":2}')
        (self.root / "pack.py").write_text(
            "import sys,zipfile,pathlib\n"
            "with zipfile.ZipFile(pathlib.Path(sys.argv[1])/'ip.zip','w') as z: z.writestr('payload', 'new')")

    def check(self, data):
        (self.root / "check.py").write_text(
            f"import sys,pathlib\n(pathlib.Path(sys.argv[1])/'check.json').write_text({data!r})")

    def release(self):
        engine = FlowEngine.from_file(self.config)
        plan = plan_release(engine, "1.0.0")
        result = execute_release_plan(engine, plan["plan_id"])
        self.assertEqual(result["status"], "released")
        return Path(result["delivery"]["directory"])

    def test_default_stale_and_offline(self):
        self.assertEqual(acceptance(FlowEngine.from_file(self.config), "audit")["status"], "blocked")
        stale = self.root / "build/fpga-flow/ip.zip"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"obsolete")
        delivery = self.release()
        self.assertTrue(verify(delivery)["archive_checked"])
        notices = delivery / "FPGAFlow-NOTICES.txt"
        original = notices.read_bytes()
        notices.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "notices"):
            verify(delivery)
        notices.write_bytes(original)
        self.assertTrue((delivery / "README.md").exists())
        self.assertIn("Apache License", (delivery / "FPGAFlow-LICENSE.txt").read_text())
        self.assertEqual((delivery / "FPGAFlow-NOTICES.txt").read_bytes(),
                         (self.root / "FPGAFlow-NOTICES.txt").read_bytes())
        self.assertFalse((delivery / "changes.patch").exists())
        with zipfile.ZipFile(delivery / "ip.zip") as z:
            self.assertEqual(z.read("payload"), b"new")
        with zipfile.ZipFile(delivery / "delivery.zip") as z:
            dest = self.root / "outside"
            z.extractall(dest)
            subprocess.run([sys.executable, str(dest / "verify.py")], check=True, capture_output=True)
        second = self.release()
        self.assertEqual(acceptance(FlowEngine.from_file(self.config), "audit")["status"], "pass")
        report = json.loads((second / "acceptance.json").read_bytes())
        self.assertEqual(report["metrics"][0]["value"], 2)
        self.assertEqual(report["stages"]["sim"]["execution"], "reused")
        (delivery / "ip.zip").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            verify(delivery)
        (self.root / "rtl/top.v").write_text("changed")
        self.assertEqual(acceptance(FlowEngine.from_file(self.config), "audit")["status"], "blocked")

    def test_custom_delivery(self):
        (self.root / "guide.md").write_text("manual")
        self.config.write_text(self.base + """
[delivery]
preset = "custom"
documents = ["guide.md"]
[delivery.artifacts]
package = "build/fpga-flow/ip.zip"
""")
        path = self.release()
        self.assertFalse((path / "README.md").exists())
        self.assertTrue((path / "guide.md").exists())
        (path / "extra").touch()
        with self.assertRaises(ValueError):
            verify(path)

    def test_gate_prevents_package(self):
        for data in ('{"covered":1}', '{"covered":false}', '{"covered":2,"covered":2}', '{"covered":NaN}'):
            with self.subTest(data=data):
                self.check(data)
                with self.assertRaises(FlowError):
                    self.release()
                self.assertFalse(list(self.root.rglob("ip.zip")))

    def test_stale_contract_and_scope(self):
        engine = FlowEngine.from_file(self.config)
        plan = plan_release(engine, "1.0.0")
        contract = self.root / "contracts/design.toml"
        contract.write_text(contract.read_text() + "\n# semantics change\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            execute_release_plan(engine, plan["plan_id"])
        self.config.write_text(self.base.replace('needs = ["sim"]', '').replace('required_suites = ["tests"]', ''))
        with self.assertRaisesRegex(ValueError, "outside release"):
            plan_release(FlowEngine.from_file(self.config), "1.0.0")

    def test_threshold_change_and_producer_tampering(self):
        delivery = self.release()
        info = json.loads((delivery / "delivery.json").read_bytes())
        producer = next(x["source"] for x in info["artifacts"] if x["filename"] == "ip.zip")
        (self.root / producer).write_bytes(b"changed")
        self.assertEqual(acceptance(FlowEngine.from_file(self.config), "audit")["status"], "blocked")
        self.config.write_text(self.base.replace("min = 2", "min = 3"))
        with self.assertRaises(FlowError):
            self.release()

    def test_clean_release_runs_transitive_metric_producer(self):
        self.config.write_text(self.base.replace('required_suites = ["tests"]', ''))
        self.assertTrue(verify(self.release())["archive_checked"])

    def test_disabled_policy_and_typo(self):
        self.config.write_text(self.base.replace("[ip]", "[ip]\nenabled=false"))
        self.assertIsNone(FlowEngine.from_file(self.config).profile.project_descriptor.ip)
        self.config.write_text(self.base.replace("[ip]", "[ip]\ncontractz={}"))
        with self.assertRaisesRegex(ValueError, "Unknown ip fields"):
            plan_release(FlowEngine.from_file(self.config), "1.0.0")

    def test_invalid_policy(self):
        for text in ('preset="unknown"', 'documents=["../a"]', 'preset="custom"', 'directory="C:/out"'):
            self.config.write_text(self.base + "\n[delivery]\n" + text)
            with self.assertRaises(ValueError):
                plan_release(FlowEngine.from_file(self.config), "1.0.0")
