"""
MCP server configuration.
"""

from pathlib import Path
import os
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MCP_SERVER_DIR = PROJECT_ROOT / "src" / "tools" / "a-share-mcp-is-just-i-need"
MCP_ENV = {
    "PATH": os.environ.get("PATH", ""),
    "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
    "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    "PYTHONDONTWRITEBYTECODE": "1",
    "USE_EASTMONEY_KLINE_FIRST": os.environ.get("USE_EASTMONEY_KLINE_FIRST", "true"),
    "ALLOW_BAOSTOCK_KLINE_FALLBACK": os.environ.get("ALLOW_BAOSTOCK_KLINE_FALLBACK", "true"),
    "EASTMONEY_TIMEOUT_SECONDS": os.environ.get("EASTMONEY_TIMEOUT_SECONDS", "8"),
    "EASTMONEY_RETRIES": os.environ.get("EASTMONEY_RETRIES", "2"),
    "BAOSTOCK_SOCKET_TIMEOUT_SECONDS": os.environ.get("BAOSTOCK_SOCKET_TIMEOUT_SECONDS", "8"),
    "BAOSTOCK_SERVER_IP": os.environ.get("BAOSTOCK_SERVER_IP", "114.94.20.73"),
}

SERVER_CONFIGS = {
    "a_share_mcp_v2": {
        "command": sys.executable,
        "args": [
            "mcp_server.py",
        ],
        "cwd": str(MCP_SERVER_DIR),
        "env": MCP_ENV,
        "transport": "stdio",
    }
}
