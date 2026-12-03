from __future__ import annotations

import asyncio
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
                             'begin_checkpoint', 'rollback_checkpoint', 'export_handoff',
                             'amd_doc_search', 'vivado_diagnostic', 'vivado_project_files'} <= names)
            parameters = StdioServerParameters(
                command=sys.executable,
                args=['-m', 'fpga_flow.cli', '--project', str(config), 'mcp'],
                env={'PYTHONPATH': str(Path(__file__).parents[1] / 'src'),
                     'FPGA_FLOW_STATE_ROOT': str(root / 'state')},
            )
            stdio_names = asyncio.run(list_tool_names(parameters))
            self.assertEqual(stdio_names, names)


if __name__ == '__main__':
    unittest.main()
