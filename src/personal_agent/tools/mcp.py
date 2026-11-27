import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import Connection

logger = logging.getLogger(__name__)

ENV_PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)}")
CONFIG_ONLY_KEYS = {"requires_env", "always_confirm", "description"}


@dataclass
class McpToolset:
    tools: list[BaseTool] = field(default_factory=list)
    tools_requiring_confirmation: set[str] = field(default_factory=set)
    connected_servers: list[str] = field(default_factory=list)


def _substitute_env(value):
    if isinstance(value, str):
        return ENV_PLACEHOLDER.sub(lambda match: os.environ.get(match.group(1), ""), value)
    if isinstance(value, dict):
        return {key: _substitute_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute_env(item) for item in value]
    return value


def _is_read_only(tool: BaseTool) -> bool:
    return bool((tool.metadata or {}).get("readOnlyHint"))


def _enabled_servers(config_path: Path) -> dict[str, dict]:
    if not config_path.exists():
        return {}
    servers = {}
    for name, server in json.loads(config_path.read_text(encoding="utf-8")).items():
        missing = [variable for variable in server.get("requires_env", []) if not os.environ.get(variable)]
        if missing:
            logger.info("MCP server %s skipped, missing env: %s", name, ", ".join(missing))
            continue
        servers[name] = server
    return servers


async def load_mcp_toolset(config_path: Path) -> McpToolset:
    toolset = McpToolset()
    for name, server in _enabled_servers(config_path).items():
        connection = cast(Connection, _substitute_env({key: value for key, value in server.items() if key not in CONFIG_ONLY_KEYS}))
        try:
            tools = await MultiServerMCPClient({name: connection}, tool_name_prefix=True).get_tools()
        except Exception as error:
            logger.warning("MCP server %s could not be loaded, continuing without it: %r", name, error)
            continue
        always_confirm = server.get("always_confirm", False)
        for tool in tools:
            if always_confirm or not _is_read_only(tool):
                toolset.tools_requiring_confirmation.add(tool.name)
        toolset.tools.extend(tools)
        toolset.connected_servers.append(name)
        logger.info("MCP server %s loaded with %d tools", name, len(tools))
    return toolset
