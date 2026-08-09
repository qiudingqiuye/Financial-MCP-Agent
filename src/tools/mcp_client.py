import asyncio

from langchain_mcp_adapters.client import MultiServerMCPClient

from src.tools.mcp_config import SERVER_CONFIGS
from src.utils.logging_config import ERROR_ICON, SUCCESS_ICON, WAIT_ICON, setup_logger

logger = setup_logger(__name__)

_mcp_client_instance = None
_mcp_tools = None
_mcp_load_lock = None


def _get_mcp_load_lock():
    global _mcp_load_lock
    if _mcp_load_lock is None:
        _mcp_load_lock = asyncio.Lock()
    return _mcp_load_lock


def print_tool_details(tools):
    """Log loaded MCP tool details for diagnostics."""
    logger.info(f"{SUCCESS_ICON} MCP tool details:")
    for index, tool in enumerate(tools, 1):
        logger.info(f"  {index}. name: {tool.name}")
        logger.info(f"     description: {tool.description}")
        for attr in ["input_schema", "parameters", "schema"]:
            if hasattr(tool, attr):
                attr_value = getattr(tool, attr)
                if attr_value:
                    logger.info(f"     {attr}: {attr_value}")
        logger.info(f"     type: {type(tool)}")
        logger.info("     " + "-" * 50)


async def get_mcp_tools():
    """
    Load LangChain-compatible tools from the configured MCP servers.

    The analysis graph fans out into several parallel agents. Without this lock,
    those agents can start multiple MCP subprocesses at the same time on Windows,
    which has repeatedly surfaced as WinError 5 in the web background process.
    """
    global _mcp_tools

    if _mcp_tools is not None:
        logger.info(f"{SUCCESS_ICON} Returning cached MCP tools.")
        return _mcp_tools

    async with _get_mcp_load_lock():
        if _mcp_tools is not None:
            logger.info(f"{SUCCESS_ICON} Returning cached MCP tools.")
            return _mcp_tools
        return await _load_mcp_tools_with_retries()


async def _load_mcp_tools_with_retries(max_attempts: int = 3, delay_seconds: float = 1.0):
    global _mcp_client_instance, _mcp_tools

    server_names = ", ".join(SERVER_CONFIGS.keys())
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            logger.info(
                f"{WAIT_ICON} Initializing MultiServerMCPClient for: {server_names} "
                f"(attempt {attempt}/{max_attempts})"
            )
            _mcp_client_instance = MultiServerMCPClient(SERVER_CONFIGS)
            logger.info(f"{WAIT_ICON} Fetching tools from MCP server 'a_share_mcp_v2'...")
            loaded_tools = await _mcp_client_instance.get_tools()
            if loaded_tools:
                _mcp_tools = loaded_tools
                logger.info(
                    f"{SUCCESS_ICON} Successfully loaded {len(_mcp_tools)} tools from 'a_share_mcp_v2'."
                )
                return _mcp_tools

            last_error = RuntimeError("No tools loaded from MCP server 'a_share_mcp_v2'.")
            logger.warning(
                f"{ERROR_ICON} No tools loaded from MCP server 'a_share_mcp_v2'. "
                "Check server logs and configuration."
            )
        except Exception as exc:
            last_error = exc
            logger.error(
                f"{ERROR_ICON} Failed to initialize MCP client or load tools on "
                f"attempt {attempt}/{max_attempts}: {exc}",
                exc_info=True,
            )

        _mcp_client_instance = None
        if attempt < max_attempts:
            await asyncio.sleep(delay_seconds)

    logger.error(f"{ERROR_ICON} MCP tools unavailable after {max_attempts} attempts: {last_error}")
    _mcp_tools = []
    return []


async def close_mcp_client_sessions():
    """Clear the cached MCP client and tools."""
    global _mcp_client_instance, _mcp_tools
    if _mcp_client_instance:
        logger.info(f"{WAIT_ICON} Closing MCP client sessions...")
        _mcp_client_instance = None
        _mcp_tools = None
        logger.info(f"{SUCCESS_ICON} MCP client cache cleared.")
    else:
        logger.info("MCP client was not initialized, no sessions to close.")


async def _main_test_mcp_client():
    logger.info("--- Testing MCP Client Tool Loading ---")
    tools = await get_mcp_tools()
    if tools:
        print(f"Successfully loaded {len(tools)} tools:")
        for tool in tools:
            print(f"- Name: {tool.name}")
    else:
        print("Failed to load tools or no tools found.")
    await close_mcp_client_sessions()
    logger.info("--- MCP Client Test Complete ---")


if __name__ == "__main__":
    asyncio.run(_main_test_mcp_client())
