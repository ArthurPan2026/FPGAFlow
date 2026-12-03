"""Optional read-only bridges to AMD Ross MCP providers."""
from __future__ import annotations

import os
from pathlib import Path
import tomllib
from typing import Any, Mapping


class ProviderError(RuntimeError):
    """A configured MCP provider could not be called safely."""


def default_local_config() -> Path:
    configured = os.environ.get("FPGA_FLOW_LOCAL_CONFIG")
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "FPGAFlow" / "fpga-flow.local.toml"
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "fpga-flow" / "fpga-flow.local.toml"


def load_provider_config(config_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(config_path).expanduser() if config_path else default_local_config()
    if not path.is_file():
        return {"config_path": str(path), "providers": {}}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ProviderError(f"Cannot read local provider config {path}: {exc}") from exc
    providers = raw.get("providers", {})
    if not isinstance(providers, dict):
        raise ProviderError("local providers must be a TOML table")
    return {"config_path": str(path.resolve()), "providers": providers}


def _mcp_result(result: Any) -> dict[str, Any]:
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json")
    if hasattr(result, "__dict__"):
        return dict(result.__dict__)
    return {"result": str(result)}


async def _call(provider: Mapping[str, Any], tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    try:
        from mcp import Client, StdioServerParameters
    except ImportError as exc:
        raise ProviderError("Install FPGAFlow with the [mcp] extra to use AMD Ross MCP providers") from exc
    url = provider.get("url")
    command = provider.get("command")
    if isinstance(url, str) and url.strip():
        connection: Any = Client(url.strip())
    elif isinstance(command, str) and command.strip():
        args = provider.get("args", [])
        env = provider.get("env", {})
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            raise ProviderError(f"Provider command args for {tool_name} must be strings")
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise ProviderError(f"Provider environment for {tool_name} must be string values")
        connection = Client(StdioServerParameters(
            command=command,
            args=args,
            env=env,
            cwd=provider.get("cwd"),
            encoding_error_handler="replace",
        ))
    else:
        raise ProviderError(f"MCP provider for {tool_name} needs url or command")
    async with connection as client:
        result = await client.call_tool(tool_name, dict(arguments))
    return _mcp_result(result)


async def search_amd_documentation(
    query: str,
    *,
    version: list[str] | None = None,
    family: list[str] | None = None,
    tool: list[str] | None = None,
    limit: int = 5,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    config = load_provider_config(config_path)
    provider = config["providers"].get("amd_doc_search", {})
    if not provider:
        return {"status": "not_configured", "provider": "amd_doc_search",
                "message": f"Configure [providers.amd_doc_search] in {config['config_path']}"}
    arguments: dict[str, Any] = {"query": query, "limit": max(1, min(limit, 20))}
    if version:
        arguments["version"] = version
    if family:
        arguments["family"] = family
    if tool:
        arguments["tool"] = tool
    try:
        response = await _call(provider, "vivado_doc_search", arguments)
    except Exception as exc:
        return {"status": "error", "provider": "amd_doc_search", "error": str(exc)}
    return {
        "status": "succeeded",
        "provider": "amd_doc_search",
        "query": query,
        "version": version or [],
        "family": family or [],
        "tool": tool or [],
        "result": response,
    }


async def diagnose_vivado_read_only(
    operation: str = "vivado_list_sessions",
    *,
    session_id: str | None = None,
    query: str | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    allowed = {"vivado_list_sessions", "vivado_status", "vivado_log_messages", "vivado_history"}
    if operation not in allowed:
        raise ProviderError(f"Vivado diagnostic operation is not in the read-only allowlist: {operation}")
    config = load_provider_config(config_path)
    provider = config["providers"].get("vivado_mcp", {})
    if not provider:
        return {"status": "not_configured", "provider": "vivado_mcp",
                "message": f"Configure [providers.vivado_mcp] in {config['config_path']}"}
    arguments: dict[str, Any] = {}
    if operation != "vivado_list_sessions":
        if not session_id:
            raise ProviderError(f"{operation} requires session_id")
        arguments["session_id"] = session_id
    if operation == "vivado_history" and query:
        arguments["search"] = query
    try:
        response = await _call(provider, operation, arguments)
    except Exception as exc:
        return {"status": "error", "provider": "vivado_mcp", "operation": operation, "error": str(exc)}
    return {"status": "succeeded", "provider": "vivado_mcp",
            "operation": operation, "session_id": session_id, "result": response}
