import base64
import json
import socket
import threading

import pytest
from mcp.client import Client
from mcp.types import ImageContent, TextContent

from blendsock import protocol
from blendsock.server import BridgeClient, BridgeCommandError, BridgeUnavailable, build_server

pytestmark = pytest.mark.anyio


class FakeBridge:
    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result if result is not None else {}
        self.error = error

    def call(self, command, params=None, timeout=60.0):
        self.calls.append((command, params or {}, timeout))
        if self.error:
            raise self.error
        return self.result


def text_of(result):
    return "\n".join(b.text for b in result.content if isinstance(b, TextContent))


# ---- tool surface ----

async def test_exposes_exactly_the_six_tools(tmp_path):
    async with Client(build_server(FakeBridge(), root=tmp_path)) as client:
        names = sorted(t.name for t in (await client.list_tools()).tools)
    assert names == sorted(["scene_info", "object_info", "run_python", "viewport_screenshot", "export_glb", "import_model"])


async def test_scene_info_forwards_and_returns_structured_result(tmp_path):
    bridge = FakeBridge(result={"scene": "Scene", "objects": []})
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("scene_info", {})
    assert not result.is_error
    assert json.loads(text_of(result)) == {"scene": "Scene", "objects": []}
    assert bridge.calls[0][0] == "scene_info"


async def test_object_info_passes_the_name(tmp_path):
    bridge = FakeBridge(result={"name": "Cube"})
    async with Client(build_server(bridge, root=tmp_path)) as client:
        await client.call_tool("object_info", {"name": "Cube"})
    assert bridge.calls == [("object_info", {"name": "Cube"}, 30.0)]


# ---- run_python ----

async def test_run_python_passes_code_and_waits_past_the_blender_timeout(tmp_path):
    bridge = FakeBridge(result={"output": "hi\n"})
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("run_python", {"code": "print('hi')", "timeout_s": 20})
    assert not result.is_error
    assert "hi" in text_of(result)
    command, params, timeout = bridge.calls[0]
    assert (command, params) == ("run_python", {"code": "print('hi')", "timeout_s": 20.0})
    assert timeout > 20


async def test_run_python_surfaces_blender_traceback(tmp_path):
    err = BridgeCommandError({"type": "NameError", "message": "name 'x' is not defined", "traceback": "Traceback ... line 1"})
    async with Client(build_server(FakeBridge(error=err), root=tmp_path)) as client:
        result = await client.call_tool("run_python", {"code": "x"})
    assert result.is_error
    assert "NameError" in text_of(result) and "line 1" in text_of(result)


async def test_run_python_rejects_out_of_range_timeout_without_calling_blender(tmp_path):
    bridge = FakeBridge()
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("run_python", {"code": "pass", "timeout_s": 0})
    assert result.is_error
    assert bridge.calls == []


async def test_unavailable_bridge_tells_user_to_press_start(tmp_path):
    bridge = FakeBridge(error=BridgeUnavailable("no token file"))
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("scene_info", {})
    assert result.is_error
    assert "Start" in text_of(result)


# ---- screenshot ----

async def test_viewport_screenshot_returns_png_image(tmp_path):
    png = b"\x89PNG\r\n\x1a\nfake"
    bridge = FakeBridge(result={"png_base64": base64.b64encode(png).decode()})
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("viewport_screenshot", {"max_size": 512})
    assert not result.is_error
    images = [b for b in result.content if isinstance(b, ImageContent)]
    assert len(images) == 1
    assert images[0].mime_type == "image/png"
    assert base64.b64decode(images[0].data) == png
    assert bridge.calls[0][1] == {"max_size": 512}


# ---- export / import paths ----

async def test_export_glb_rejects_paths_outside_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    bridge = FakeBridge()
    async with Client(build_server(bridge, root=root)) as client:
        result = await client.call_tool("export_glb", {"path": str(tmp_path / "x.glb")})
    assert result.is_error
    assert bridge.calls == []


async def test_export_glb_sends_resolved_path_and_creates_parent(tmp_path):
    bridge = FakeBridge(result={"path": "p", "bytes": 10})
    target = tmp_path / "models" / "sofa.glb"
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("export_glb", {"path": str(target), "selection_only": True})
    assert not result.is_error
    assert target.parent.is_dir()
    assert bridge.calls[0][:2] == ("export_glb", {"path": str(target.resolve()), "selection_only": True, "apply_modifiers": True})


async def test_export_glb_refuses_to_overwrite_unless_asked(tmp_path):
    target = tmp_path / "a.glb"
    target.write_bytes(b"old")
    bridge = FakeBridge(result={})
    async with Client(build_server(bridge, root=tmp_path)) as client:
        refused = await client.call_tool("export_glb", {"path": str(target)})
        allowed = await client.call_tool("export_glb", {"path": str(target), "overwrite": True})
    assert refused.is_error and not allowed.is_error
    assert len(bridge.calls) == 1


async def test_import_model_rejects_blend_and_missing_files(tmp_path):
    (tmp_path / "scene.blend").write_bytes(b"x")
    bridge = FakeBridge()
    async with Client(build_server(bridge, root=tmp_path)) as client:
        blend = await client.call_tool("import_model", {"path": str(tmp_path / "scene.blend")})
        missing = await client.call_tool("import_model", {"path": str(tmp_path / "none.glb")})
    assert blend.is_error and missing.is_error
    assert bridge.calls == []


async def test_import_model_forwards_existing_model(tmp_path):
    f = tmp_path / "chair.fbx"
    f.write_bytes(b"x")
    bridge = FakeBridge(result={"objects": ["Chair"]})
    async with Client(build_server(bridge, root=tmp_path)) as client:
        result = await client.call_tool("import_model", {"path": str(f)})
    assert not result.is_error
    assert bridge.calls[0][:2] == ("import_model", {"path": str(f.resolve())})


# ---- BridgeClient over a real unix socket ----

class FakeAddon:
    """Minimal stand-in for the addon's socket loop."""

    def __init__(self, directory, token, reply=None, delay=0.0):
        protocol.prepare_bridge_dir(directory)
        protocol.write_token(directory, token)
        self.token = token
        self.reply = reply
        self.delay = delay
        self.received = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(protocol.socket_path(directory)))
        self.sock.listen(1)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    req = protocol.recv_message(conn)
                except Exception:
                    continue
                self.received.append(req)
                if not protocol.token_matches(self.token, req.get("token")):
                    continue
                if self.delay:
                    threading.Event().wait(self.delay)
                protocol.send_message(conn, self.reply or {"id": req["id"], "ok": True, "result": {"echo": req["command"]}})

    def close(self):
        self.sock.close()


def test_bridge_client_round_trip_with_token(short_dir):
    addon = FakeAddon(short_dir, "tok-123")
    try:
        result = BridgeClient(short_dir).call("scene_info", {}, timeout=2)
    finally:
        addon.close()
    assert result == {"echo": "scene_info"}
    assert addon.received[0]["token"] == "tok-123"
    assert addon.received[0]["command"] == "scene_info"


def test_bridge_client_without_token_file_is_unavailable(short_dir):
    with pytest.raises(BridgeUnavailable):
        BridgeClient(short_dir).call("scene_info", {}, timeout=1)


def test_bridge_client_with_stale_token_is_unavailable(short_dir):
    addon = FakeAddon(short_dir, "current")
    protocol.write_token(short_dir, "stale")
    try:
        with pytest.raises(BridgeUnavailable):
            BridgeClient(short_dir).call("scene_info", {}, timeout=2)
    finally:
        addon.close()


def test_bridge_client_raises_command_error_from_blender(short_dir):
    addon = FakeAddon(short_dir, "t", reply={"id": 1, "ok": False, "error": {"type": "KeyError", "message": "no object 'X'"}})
    try:
        with pytest.raises(BridgeCommandError) as exc:
            BridgeClient(short_dir).call("object_info", {"name": "X"}, timeout=2)
    finally:
        addon.close()
    assert "KeyError" in str(exc.value) and "no object 'X'" in str(exc.value)


def test_bridge_client_times_out(short_dir):
    addon = FakeAddon(short_dir, "t", delay=2)
    try:
        with pytest.raises(BridgeUnavailable) as exc:
            BridgeClient(short_dir).call("scene_info", {}, timeout=0.3)
    finally:
        addon.close()
    assert "timed out" in str(exc.value)
