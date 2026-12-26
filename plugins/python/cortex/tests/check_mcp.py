# SPDX-License-Identifier: GPL-3.0-or-later
"""Real stdio + filesystem transport, deliberately synthetic provider, no real canvas."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bridge

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def dispatch(command):
    yield
    if command["op"] == "see":
        assert command["args"]["region"] == [10, 5, 1, 1]
        return dict(doc="demo", size=[1, 1], png=PNG)
    if command["op"] == "status":
        return dict(backend="fixture")
    raise ValueError("fixture rejection")


async def test(home):
    q = bridge.Queue()

    async def pump():
        while True:
            q.tick(dispatch)
            await asyncio.sleep(.01)
    task = asyncio.create_task(pump())
    p = StdioServerParameters(command=sys.executable, args=[str(ROOT/"server.py")],
                              env=dict(os.environ, HOME=home, USERPROFILE=home))
    try:
        async with stdio_client(p) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                all_tools = (await session.list_tools()).tools
                assert len(all_tools) == 10, all_tools
                guide = await session.read_resource("cortex://guide")
                assert "cortex_draw" in guide.contents[0].text
                for title in ("Как построить рисунок", "Свет, объём и край", "Слишком жёсткий лайн"):
                    assert title in guide.contents[0].text
                status = await session.call_tool("cortex_status", {})
                assert json.loads(status.content[0].text)["backend"] == "fixture"
                view = await session.call_tool("cortex_see", dict(doc="demo", region=[10, 5, 1, 1]))
                assert not view.isError and view.content[1].type == "image", view
                assert view.content[1].data == PNG
                error = await session.call_tool("cortex_state", dict(doc="demo"))
                assert error.isError and "fixture rejection" in error.content[0].text
                print("PASS: stdio, 10 tools, JSON, PNG, error propagation")
    finally:
        task.cancel()
        q.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        with patch.object(bridge, "HOME", Path(home)/".krita-cortex"):
            asyncio.run(test(home))
