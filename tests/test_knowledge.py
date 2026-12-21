import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from fpga_flow import knowledge


class KnowledgeTests(unittest.TestCase):
    def test_independent_timebase_and_request_collisions(self):
        timing = knowledge.query("show", "TIME-002")["item"]
        for term in ("独立参考时钟", "实际完成量", "丢弃量", "超出余量", "最长连续缺口"):
            self.assertIn(term, timing["check"])
        for term in ("消费端暂停", "实时输入"):
            self.assertIn(term, timing["boundary"])
        for term in ("音频播放", "周期采样"):
            self.assertIn(term, timing["when"])
        hits = knowledge.query("search", "服务缺口")["items"]
        self.assertIn("TIME-002", {entry["id"] for entry in hits})
        transactions = knowledge.query("show", "TXN-002")["item"]
        for term in ("同拍到达", "延后一拍", "地址保持", "排队次序"):
            self.assertIn(term, transactions["check"])

    def test_storage_units_and_latency_are_discoverable(self):
        for key, term in (("MEM-001", "地址换算"), ("TEST-006", "外设响应延迟")):
            self.assertEqual(knowledge.query("show", key)["origin"], "bundled")
            results = knowledge.query("search", term)["items"]
            self.assertIn(key, {row["id"] for row in results})
            self.assertIn("verification", knowledge.query("show", key)["item"]["features"])

    def test_shared_memory_completion_distinguishes_stale_data(self):
        hits = knowledge.query("search", "提交标记")["items"]
        self.assertIn("MEM-002", {item["id"] for item in hits})
        guide = knowledge.query("show", "MEM-002")["item"]
        self.assertTrue({"memory", "firmware", "dma"} <= set(guide["features"]))
        for term in ("缓存行", "写响应", "载荷", "迟到写入", "隔离缓冲区"):
            self.assertIn(term, guide["check"])
        for term in ("硬件一致性", "完成队列", "并发"):
            self.assertIn(term, guide["boundary"])

    def test_storage_ownership_keeps_source_ack_and_commit_separate(self):
        hits = knowledge.query("search", "持久化目标")["items"]
        self.assertIn("MEM-003", {item["id"] for item in hits})
        entry = knowledge.query("show", "MEM-003")["item"]
        self.assertIn("通道和代次", entry["principle"])
        for term in ("首次覆盖", "重叠通道", "短写", "后台重试", "退出"):
            self.assertIn(term, entry["check"])
        self.assertIn("独立且不重叠", entry["boundary"])

    def test_local_routing_guidance_requires_whole_design_signoff(self):
        hits = knowledge.query("search", "局部布线")["items"]
        self.assertIn("PPA-003", {item["id"] for item in hits})
        guide = knowledge.query("show", "PPA-003")["item"]
        self.assertEqual(guide["stage"], "implementation")
        for term in ("检查点摘要", "原约束", "全网连通", "建立与保持", "退回基线"):
            self.assertIn(term, guide["check"])
        self.assertIn("固定资源", guide["check"])
        self.assertIn("原语", guide["boundary"])

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name)
        setting = patch.dict(knowledge.os.environ, {"FPGA_FLOW_STATE_ROOT": state.name})
        setting.start()
        self.addCleanup(setting.stop)

    def test_contributions_are_shared_reviewed_and_version_checked(self):
        path = self.state / "lesson.toml"
        text = """# keep this note private
[QUEUE-901]
title = "Queue observation"
principle = "Count accepted writes and retired reads separately."
kind = "pattern"
stage = "verification"
features = ["queue_probe"]
when = "Accounting for queued transfers."
check = "Hold the output and accept a write."
boundary = "Model cancellations separately."
"""
        path.write_text(text, encoding="utf8")
        preview = knowledge.contribute(path)
        self.assertEqual(preview["status"], "preview")
        self.assertFalse(Path(preview["path"]).exists())
        saved = knowledge.contribute(path, apply=True)
        self.assertEqual(saved["status"], "added")
        self.assertNotIn("private", Path(saved["path"]).read_text(encoding="utf8"))
        self.assertEqual(knowledge.contribute(path, apply=True)["status"], "unchanged")
        self.assertEqual(knowledge.query("show", "QUEUE-901")["origin"], "local")
        self.assertEqual(knowledge.query("recommend", features=["queue_probe"])["count"], 1)
        self.assertEqual(knowledge.query("search", "Queue observation")["count"], 1)
        for invalid in (text.replace("901", "902"), text.replace("QUEUE-901", "CDC-001"),
                        text + 'project = "project-specific"', text + '[QUEUE-902]'):
            path.write_text(invalid, encoding="utf8")
            with self.assertRaises(ValueError):
                knowledge.contribute(path, apply=True)
        path.write_text(text.replace("accept a write", "accept two writes"), encoding="utf8")
        with self.assertRaises(ValueError):
            knowledge.contribute(path, apply=True)
        self.assertEqual(knowledge.contribute(path, apply=True, replace=saved["sha256"])["status"], "updated")
        path.write_text(text, encoding="utf8")
        with self.assertRaises(ValueError):
            knowledge.contribute(path, apply=True, replace=saved["sha256"])
        self.assertEqual(knowledge.query("audit")["local_count"], 1)

    def test_feedback_is_distinct_from_state_changes(self):
        item = knowledge.query("show", "TEST-005")["item"]
        for term in ("相同值", "上下限", "计时回绕", "错峰", "持久化"):
            self.assertIn(term, item["check"])
        self.assertIn("写一清零", item["boundary"])

    def test_transport_and_polling_boundaries(self):
        burst = knowledge.query("show", "TEST-004")["item"]
        self.assertIn("最长编号", burst["check"])
        self.assertIn("低水位恢复", burst["check"])
        self.assertIn("连接代次", burst["check"])
        self.assertIn("短脉冲", burst["boundary"])
        self.assertIn("流控", burst["boundary"])
        cache = knowledge.query("show", "BUILD-002")["item"]
        self.assertIn("嵌套配置", cache["check"])
        self.assertIn("固化", cache["boundary"])
        polling = knowledge.query("show", "TEST-003")["item"]
        self.assertIn("原截止时间", polling["check"])
        self.assertIn("不可自动重发", polling["boundary"])
        self.assertIn("错误事务号", polling["check"])
        self.assertIn("协商失败", polling["boundary"])

    def test_case_catalog(self):
        result = knowledge.query("audit")
        self.assertEqual(result["scope"], "reusable_guidance")
        self.assertEqual(sum(result["by_stage"].values()), result["count"])
        self.assertIn("multiple_clocks", result["feature_tags"])
        compact = knowledge.query("list")
        self.assertEqual(compact["count"], result["count"])
        for brief in compact["items"]:
            self.assertNotIn("check", brief)
            full = knowledge.query("show", brief["id"].lower())["item"]
            self.assertEqual(full["id"], brief["id"])
            self.assertTrue(full["principle"] and full["when"] and full["boundary"] and full["check"])
            self.assertFalse({"case", "observed", "source", "project"} & full.keys())

    def test_search_matches_all_terms(self):
        for term, key in (("async fifo", "FIFO-003"), ("CDC handshake", "CDC-001"),
                          ("形式化 空证明", "FORMAL-001"), ("计数器 回绕", "MEAS-002")):
            with self.subTest(term=term):
                self.assertIn(key, {entry["id"] for entry in knowledge.query("search", term)["items"]})
        self.assertEqual(knowledge.query("search", "cdc nonexisting42")["count"], 0)
        with self.assertRaises(ValueError):
            knowledge.query("search", "")
        with self.assertRaises(ValueError):
            knowledge.query("show", "../cases")

    def test_recommend_avoids_unrelated_rules(self):
        def ids(*tags):
            return {r["id"] for r in knowledge.query("recommend", features=list(tags))["items"]}
        self.assertNotIn("CDC-001", ids("multiple_clocks"))
        self.assertIn("CDC-001", ids("multiple_clocks", "coherent_bus"))
        self.assertNotIn("AXIS-001", ids("runtime_configuration", "video"))
        self.assertIn("AXIS-001", ids("runtime_configuration", "frame", "axis"))
        self.assertNotIn("AXIS-003", ids("stream"))
        self.assertNotIn("FORMAL-002", ids("reset"))
        self.assertNotIn("FIFO-003", ids("throughput"))
        self.assertIn("AXIS-003", ids("axi4_stream"))
        self.assertIn("FIFO-003", ids("asynchronous_fifo"))
        peripheral = ids("axi4_lite", "transactions")
        self.assertIn("AXIL-001", peripheral)
        self.assertFalse({"CDC-001", "AXIS-001", "AXIS-002", "AXIS-003", "FIFO-003"} & peripheral)
        self.assertFalse(ids("combinational"))

    def test_audit_detects_invalid_fields(self):
        data = (knowledge._DATA / "cases.toml").read_text(encoding="utf8")
        with tempfile.TemporaryDirectory() as tmp, patch.object(knowledge, "_DATA", Path(tmp)):
            entry = """[QUEUE-017]
title = "Bounded storage"
principle = "Accepted traffic consumes capacity until retired."
kind = "pattern"
stage = "architecture"
features = ["buffers"]
when = "Storage is finite."
check = "Stall the consumer while accepting data."
boundary = "Account for explicit cancellation."
"""
            (Path(tmp) / "cases.toml").write_text(entry, encoding="utf8")
            self.assertEqual(knowledge.query("audit")["count"], 1)
            for bad in ("", entry + 'observed = "local measurement"\n',
                        entry + 'case = 1\n', entry + 'requires = ["unknown"]\n',
                        data.replace("principle =", "missing =", 1),
                        data.replace("when =", "missing =", 1)):
                (Path(tmp) / "cases.toml").write_text(bad, encoding="utf8", newline="\n")
                with self.assertRaises(ValueError):
                    knowledge.query("audit")

    def test_documentation_guidance_and_installed_examples(self):
        from fpga_flow.ip_figures import check_figures

        expected = {"DOC-002", "DOC-003", "DOC-004", "DOC-005", "DOC-006"}
        recommended = knowledge.query("recommend", features=["documentation"])
        self.assertTrue(expected.issubset({r["id"] for r in recommended["items"]}))
        self.assertFalse(expected.intersection(
            r["id"] for r in knowledge.query("recommend", features=["multiple_clocks"])["items"]))
        root = Path(knowledge.skill("install", self.state)["path"])
        for doc in root.rglob("*.md"):
            for link in re.findall(r"\]\(([^)#]+)\)", doc.read_text(encoding="utf8")):
                if "://" not in link:
                    target = (doc.parent / link).resolve()
                    self.assertTrue(target.is_relative_to(root) and target.is_file(), link)
        assets = root / "assets"
        guides = [assets / f"product-guide{suffix}.md" for suffix in ("", ".zh-CN")]
        for guide in guides:
            result = check_figures(root, [guide], display_width=910)
            self.assertFalse(result["errors"], result)
            self.assertEqual({item["source"] for item in result["figures"]},
                             {"assets/counter.drawio", "assets/backpressure.json"})

        # Reconstruct values at rising edges rather than merely checking signal names.
        source = assets / "backpressure.json"
        signals = json.loads(source.read_bytes())["signal"]
        def expand(wave):
            samples = []
            for symbol in wave:
                samples.append(samples[-1] if symbol == "." else symbol)
            return "".join(samples)
        traces = {s["name"]: expand(s["wave"]) for s in signals}
        transfers = []
        for i in range(1, len(traces["ACLK"])):
            if traces["ACLK"][i - 1:i + 1] == "01":
                if traces["TVALID"][i] == traces["TREADY"][i] == "1":
                    transfers.append(traces["TLAST"][i])
        self.assertEqual(transfers, ["1", "0"])
        source.write_bytes(source.read_bytes() + b" ")
        self.assertEqual(knowledge.skill("doctor", self.state)["missing_or_modified"],
                         ["assets/backpressure.json"])

    def test_install_and_preserve_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIn("fpga-flow-ip", knowledge.skill("list")["items"])
            self.assertEqual(knowledge.skill("doctor", root)["status"], "blocked")
            folder = Path(knowledge.skill("info", root)["path"])
            self.assertFalse(folder.exists())
            self.assertTrue(knowledge.skill("install", root)["created"])
            self.assertFalse(knowledge.skill("install", root)["created"])
            self.assertEqual(knowledge.skill("doctor", root)["status"], "pass")
            main = folder / "SKILL.md"
            links = re.findall(r"\]\((references/[^)]+)\)", main.read_text(encoding="utf8"))
            self.assertTrue(links)
            for link in links:
                self.assertTrue((folder / link).is_file())
            main.write_bytes(b"local edits")
            self.assertEqual(knowledge.skill("doctor", root)["missing_or_modified"], ["SKILL.md"])
            with self.assertRaises(ValueError):
                knowledge.skill("install", root)
            self.assertEqual(main.read_bytes(), b"local edits")

    def test_no_install_through_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            other = root / "external"
            other.mkdir()
            try:
                (root / ".agents").symlink_to(other, target_is_directory=True)
            except OSError:
                self.skipTest("Directory symlinks unavailable")
            with self.assertRaises(ValueError):
                knowledge.skill("install", root)
            self.assertEqual(list(other.iterdir()), [])
