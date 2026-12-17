"""IP documentation contract, structured checks and publication boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from fpga_flow.ip_docs import policy, run_docs, verify_embedded
from fpga_flow.ip_scaffold import initialize


class DocumentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        initialize(self.root, "RegisterPort", "axi4-lite-peripheral", apply=True)
        self.config = self.root / "fpga-project.toml"
        self.guide = self.root / "docs/product-guide.zh-CN.md"

    def test_plan_check_and_review_are_read_only(self):
        self.assertTrue(run_docs(self.config, "plan")["policy"]["embed"])
        report = run_docs(self.config, "review")
        self.assertEqual(report["engineering_signoff"], "pending")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["ports_checked"], 21)
        self.assertEqual(report["registers_checked"], 1)
        self.assertFalse((self.root / "build").exists())

    def test_drift_blocked(self):
        base = self.guide.read_text(encoding="utf-8")
        for before, after in [("IN | 12", "OUT | 12"), ("OUT | 32", "OUT | 16"),
                              ("1.0.0", "1.0.01"), ("0x00000000", "0x00000001"),
                              ("100 MHz", "110 MHz"), ("验证范围", "TODO"),
                              ("验证范围", "[失效链接](missing.md)")]:
            with self.subTest(before=before):
                self.assertIn(before, base)
                self.guide.write_text(base.replace(before, after), encoding="utf-8")
                self.assertEqual(run_docs(self.config, "check")["status"], "blocked")

    def test_policy(self):
        self.assertEqual(policy({"profile": "minimal"})["languages"], ["en"])
        self.assertFalse(policy({"profile": "standard"})["pdf"])
        for raw in ({"rtl": "../top.v"}, {"pdf": 1}, {"embed": True, "pdf": False},
                    {"languages": ["zh-CN"], "primary_language": "en"}, {"typo": False}):
            with self.assertRaises(ValueError):
                policy(raw)

    def test_lint_is_separate_from_signoff(self):
        text = self.guide.read_text(encoding="utf-8") + "\n复位后适当延时。\n"
        self.guide.write_text(text, encoding="utf-8")
        report = run_docs(self.config, "review")
        self.assertEqual(report["status"], "pass")
        self.assertTrue(report["warnings"])

    def test_archive_rejects_missing_mapping_and_stale_source(self):
        xml = """<component><view><envIdentifier>:vivado.xilinx.com:docs.productguide</envIdentifier>
        <fileSetRef><localName>x</localName></fileSetRef></view><fileSet><name>x</name>
        <file><name>doc/product-guide.pdf</name></file></fileSet></component>"""
        archive = self.root / "core.zip"
        report = run_docs(self.config, "check")
        for variant in ("correct", "missing", "stale", "broken", "no-notice"):
            with ZipFile(archive, "w") as z:
                z.writestr("ip_repo/component.xml", xml if variant != "missing" else "<component/>")
                z.writestr("ip_repo/doc/product-guide.pdf", b"%PDF-1.7\n%%EOF")
                z.writestr("docs/product-guide.zh-CN.pdf",
                           b"bad" if variant == "broken" else b"%PDF-1.7\n%%EOF")
                for path in report["inputs"]:
                    if variant == "no-notice" and path == "FPGAFlow-NOTICES.txt":
                        continue
                    if variant == "stale" and path.endswith("svg"):
                        continue
                    z.write(self.root / path, path)
            if variant == "correct":
                self.assertEqual(len(verify_embedded([archive], report)), 2)
            else:
                with self.assertRaises(ValueError):
                    verify_embedded([archive], report)
