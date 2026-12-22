"""The tools on mcp 1.x (FastMCP), as in an env that keeps mcp<2 for other servers.
Skipped where mcp 2.x is installed; test_marty_mcp.py covers the tools themselves."""
import anyio
import pytest

mcp = pytest.importorskip('mcp')
pytest.importorskip('mcp.server.fastmcp', reason="mcp 2.x: see test_marty_mcp.py")
from mcp.shared.memory import create_connected_server_and_client_session

from marty_mcp import server as tools
from test_marty_mcp import Bench


def test_the_tools_run_on_mcp_1():
    bench = Bench()

    async def go():
        server = tools.build(fetch=bench.fetch)
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            look = await client.call_tool('look', {})
            return names, look
    names, look = anyio.run(go)
    assert {'look', 'run_task', 'run_status', 'stop_run'} <= names
    assert not look.isError and [c.type for c in look.content] == ['text', 'image']
