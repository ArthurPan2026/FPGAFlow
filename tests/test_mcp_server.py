from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

try:
    import mcp  # type: ignore[import-not-found]
except ImportError:
    mcp = None

from fpga_flow.intake import inspect_project, project_manifest_template
from fpga_flow.mcp_server import create_server


@unittest.skipIf(mcp is None, 'optional MCP extra is not installed')
class McpServerTests(unittest.TestCase):
    def test_blocked_plan_has_machine_readable_reasons(self):
        from fpga_flow.ip_scaffold import initialize
        from mcp import Client
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialize(root, "audit", "axi4-lite-peripheral", apply=True)
            server = create_server(root / "fpga-project.toml")

            async def exercise():
                async with Client(server) as client:
                    reply = await client.call_tool("plan", {"changed_paths": ["rtl/top.v"]})
                    plan = json.loads(reply.content[0].text)
                    self.assertEqual(plan["status"], "blocked")
                    reply = await client.call_tool("execute_plan", {"plan_id": plan["plan_id"]})
                    self.assertEqual(json.loads(reply.content[0].text), {
                        "status": "blocked", "plan_id": plan["plan_id"],
                        "blockers": plan["blockers"], "commands_launched": False})

            asyncio.run(exercise())
            self.assertFalse(list(root.rglob("run.json")))

    def test_ip_producer_read_only_tools(self):
        from fpga_flow.ip_scaffold import initialize
        from mcp import Client
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialize(root, "Bridge", "axis-async-bridge", apply=True)
            server = create_server(root / "fpga-project.toml")

            async def exercise():
                async with Client(server) as client:
                    for name, arguments, field, expected in (
                        ("ip_design_review", {}, "status", "pass"),
                        ("ip_docs_review", {}, "status", "pass"),
                        ("ip_acceptance_status", {}, "status", "incomplete"),
                        ("ip_delivery_plan", {}, "preset", "ip-standard"),
                        ("knowledge_search", {"term": "FIFO-003"}, "status", "pass"),
                        ("knowledge_recommend", {}, "status", "pass"),
                    ):
                        result = await client.call_tool(name, arguments)
                        data = json.loads(result.content[0].text)
                        self.assertEqual(data[field], expected, name)
                        if name.startswith("knowledge"):
                            self.assertGreater(data["count"], 0)

            asyncio.run(exercise())
            self.assertFalse(list(root.rglob("run.json")))

    def test_stdio_server_exposes_project_workflow_tools(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'src').mkdir()
            report = inspect_project(root)
            config = root / 'fpga-project.toml'
            config.write_text(project_manifest_template(report), encoding='utf-8')
            server = create_server(config)
            from mcp import Client, StdioServerParameters

            async def list_tool_names(client_target) -> set[str]:
                async with Client(client_target) as client:
                    result = await client.list_tools()
                    return {item.name for item in result.tools}

            names = asyncio.run(list_tool_names(server))
            self.assertTrue({'inspect_project', 'preview_project_manifest', 'plan', 'execute_plan',
                             'simulation_plan', 'simulation_history', 'simulation_providers',
                             'physical_query', 'implementation_history', 'plan_status', 'candidate_review', 'timing_recheck',
                             'study_plan', 'capability_draft', 'next_experiment',
                             'staged_plan', 'device_state_review', 'transform_review', 'design_transfer', 'optimization_plan', 'optimization_evidence', 'study_report', 'change_impact', 'build_advice', 'timing_review', 'suggest_experiment',
                             'ip_design_review', 'ip_acceptance_status', 'ip_delivery_plan',
                             'knowledge_search', 'knowledge_recommend',
                             'begin_checkpoint', 'rollback_checkpoint', 'export_handoff',
                             'amd_doc_search', 'vivado_diagnostic', 'vivado_project_files'} <= names)
            parameters = StdioServerParameters(
                command=sys.executable,
                args=['-m', 'fpga_flow.cli', '--project', str(config), 'mcp'],
                env={'PYTHONPATH': str(Path(__file__).parents[1] / 'src'),
                     'XDG_STATE_HOME': str(root / 'xdg-state'),
                     'FPGA_FLOW_STATE_ROOT': str(root / 'state')},
            )
            stdio_names = asyncio.run(list_tool_names(parameters))
            self.assertEqual(stdio_names, names)


if __name__ == '__main__':
    unittest.main()
