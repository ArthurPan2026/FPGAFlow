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

from fpga_flow.ross_bridge import ProviderError, diagnose_vivado_read_only, search_amd_documentation


@unittest.skipIf(mcp is None, 'optional MCP extra is not installed')
class RossBridgeTests(unittest.TestCase):
    def test_doc_search_forwards_to_configured_mcp_provider(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server_script = root / 'server.py'
            server_script.write_text('''from mcp.server import MCPServer
mcp = MCPServer("AMD test docs")
@mcp.tool()
def vivado_doc_search(query: str, limit: int = 5) -> str:
    return f"query={query};limit={limit}"
if __name__ == "__main__":
    mcp.run(transport="stdio")
''', encoding='utf-8')
            config = root / 'fpga-flow.local.toml'
            config.write_text(f'''[providers.amd_doc_search]
command = {server_script.as_posix()!r}
args = []
'''.replace("'", '"'), encoding='utf-8')
            # Use the same interpreter as the MCP test process.
            config.write_text(f'''[providers.amd_doc_search]
command = "{sys.executable}"
args = ["{server_script}"]
''', encoding='utf-8')
            result = asyncio.run(search_amd_documentation('Vivado compile order', limit=3,
                                                          config_path=config))
            self.assertEqual(result['status'], 'succeeded')
            self.assertIn('Vivado compile order', str(result['result']))
            self.assertIn('limit=3', str(result['result']))

    def test_vivado_bridge_rejects_unbounded_tcl_tools(self) -> None:
        with self.assertRaisesRegex(ProviderError, 'read-only allowlist'):
            asyncio.run(diagnose_vivado_read_only('run_tcl', session_id='session-1'))


if __name__ == '__main__':
    unittest.main()
