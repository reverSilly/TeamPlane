"""本机 MCP 自检服务：不依赖校园网，验证「出站 MCP 链路」是否是通的。

为什么需要它：交大的 http MCP 端点只在校园网/VPN 内可达，校外调试时
「连接探测失败」到底是代码问题还是网络问题，光看报错分不出来。先在自己的
电脑上起一个最小的 streamable-http MCP，再用同样的接口去探测，就能把两者分开。

用法（两个终端）：

    # 1) 起服务（默认 127.0.0.1:8799）
    cd TeamPlane-v0.8.2 && PYTHONPATH=. .venv/bin/python scripts/mcp_selftest.py

    # 2) 探测它：界面在 右侧工作台 → MCP → 登记 http://127.0.0.1:8799/mcp → 连接探测
    #    也可以直接打接口
    curl -s -X POST http://127.0.0.1:8000/api/mcp/servers \
      -H 'content-type: application/json' \
      -d '{"name":"selftest","zone":"custom","transport":"http","url":"http://127.0.0.1:8799/mcp"}'

探测成功应当看到 tools = ["echo", "ping"]，并且 ping 返回 selftest-ok。
若自检也失败，才是真的代码/依赖问题（先看 app/services/mcp_servers.py 的 _session）。
"""

from __future__ import annotations

import os

try:  # MCP 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer
except ImportError:  # MCP 2.x
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        from mcp.server import MCPServer

mcp = MCPServer("teamplane-selftest")


@mcp.tool()
def echo(text: str) -> str:
    """回显一段文字，用来验证带参数的工具调用。"""
    return f"echo: {text}"


@mcp.tool()
def ping() -> str:
    """无参工具，用来验证零参数调用。固定返回 selftest-ok。"""
    return "selftest-ok"


if __name__ == "__main__":
    host = os.environ.get("MCP_SELFTEST_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_SELFTEST_PORT", "8799"))
    print(f"MCP 自检服务启动：http://{host}:{port}/mcp （Ctrl+C 结束）")
    mcp.run(transport="streamable-http", host=host, port=port)
