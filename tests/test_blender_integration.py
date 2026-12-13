"""End to end: MCP tools -> BridgeClient -> unix socket -> addon in a real headless Blender."""

import json
import os
import socket
import stat
import subprocess
import time
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.types import TextContent

from blendsock import protocol
from blendsock.server import BridgeClient, build_server

ROOT = Path(__file__).resolve().parents[1]
BLENDER = Path(os.environ.get("BLENDER_BIN", "/Applications/Blender.app/Contents/MacOS/Blender"))

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not BLENDER.exists(), reason=f"Blender not found at {BLENDER} (set BLENDER_BIN)"),
]


def text_of(result):
    return "\n".join(b.text for b in result.content if isinstance(b, TextContent))


@pytest.fixture
def blender(short_dir):
    proc = subprocess.Popen(
        [str(BLENDER), "-b", "--factory-startup", "--python", str(ROOT / "tests" / "blender_harness.py"),
         "--", str(ROOT / "addon"), str(short_dir)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    deadline = time.monotonic() + 60
    while protocol.read_token(short_dir) is None:
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            pytest.fail(f"Blendsock did not start:\n{proc.stdout.read()}")
        time.sleep(0.1)
    yield short_dir, proc
    (short_dir / "stop").touch()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()


async def test_tools_drive_a_real_blender(blender, tmp_path):
    bridge_dir, proc = blender
    server = build_server(BridgeClient(bridge_dir), root=tmp_path)
    async with Client(server) as client:
        scene = json.loads(text_of(await client.call_tool("scene_info", {})))
        assert "Cube" in [o["name"] for o in scene["objects"]]

        made = await client.call_tool("run_python", {"code": (
            "for o in list(bpy.data.objects):\n"
            "    bpy.data.objects.remove(o)\n"
            "bpy.ops.mesh.primitive_cube_add(size=2)\n"
            "bpy.context.active_object.name = 'BridgeCube'\n"
            "print('made', len(bpy.data.objects))\n"
        )})
        assert not made.is_error, text_of(made)
        assert "made 1" in text_of(made)

        info = json.loads(text_of(await client.call_tool("object_info", {"name": "BridgeCube"})))
        assert info["dimensions"] == [2.0, 2.0, 2.0]
        assert info["mesh"]["vertices"] == 8

        missing = await client.call_tool("object_info", {"name": "Nope"})
        assert missing.is_error and "KeyError" in text_of(missing)

        failed = await client.call_tool("run_python", {"code": "x = 1\nundefined_name\n"})
        assert failed.is_error
        assert "NameError" in text_of(failed) and "<blendsock>" in text_of(failed)

        out = tmp_path / "out" / "cube.glb"
        exported = await client.call_tool("export_glb", {"path": str(out)})
        assert not exported.is_error, text_of(exported)
        assert out.read_bytes()[:4] == b"glTF"

        imported = await client.call_tool("import_model", {"path": str(out)})
        assert not imported.is_error, text_of(imported)
        assert json.loads(text_of(imported))["objects"]

        shot = await client.call_tool("viewport_screenshot", {})
        assert shot.is_error and "running without one" in text_of(shot)


def test_socket_and_token_are_private(blender):
    bridge_dir, _ = blender
    assert stat.S_IMODE(os.stat(bridge_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(protocol.socket_path(bridge_dir)).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(protocol.token_path(bridge_dir)).st_mode) == 0o600


def test_wrong_token_gets_no_reply(blender):
    bridge_dir, _ = blender
    sock = protocol.connect_unix(protocol.socket_path(bridge_dir), timeout=5)
    with sock:
        protocol.send_message(sock, {"id": 1, "token": "wrong", "command": "scene_info", "params": {}})
        with pytest.raises(protocol.ConnectionClosed):
            protocol.recv_message(sock)


def test_stop_removes_socket_and_token(blender):
    bridge_dir, proc = blender
    (bridge_dir / "stop").touch()
    proc.wait(timeout=30)
    output = proc.stdout.read()
    assert "HARNESS_DONE" in output, output
    assert not protocol.socket_path(bridge_dir).exists()
    assert not protocol.token_path(bridge_dir).exists()
