"""MCP stdio server that forwards tool calls to the Blender addon over a unix socket."""

import base64
import itertools
import os
import socket
from pathlib import Path

import anyio
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from blendsock import protocol

ROOT_ENV = "BLENDSOCK_ROOT"
DEFAULT_TIMEOUT_S = 30.0
EXPORT_SUFFIXES = {".glb"}
IMPORT_SUFFIXES = {".glb", ".gltf", ".fbx", ".obj"}

START_HINT = "Blendsock is not running. In Blender, open the 3D view sidebar (N) > Blendsock tab and press Start."


class BridgeUnavailable(Exception):
    """Blender is not reachable: bridge stopped, restarted, or too slow to answer."""


class BridgeCommandError(Exception):
    """Blender ran the command and reported an error."""

    def __init__(self, error):
        self.error = error if isinstance(error, dict) else {"message": str(error)}
        kind = self.error.get("type") or "Error"
        message = self.error.get("message") or ""
        tb = self.error.get("traceback")
        super().__init__(f"{kind}: {message}" + (f"\n{tb}" if tb else ""))


class BridgeClient:
    """Sends one request per connection, reading the current token each time."""

    _ids = itertools.count(1)

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else None

    def call(self, command, params=None, timeout=DEFAULT_TIMEOUT_S):
        directory = self.directory or protocol.bridge_dir()
        token = protocol.read_token(directory)
        if not token:
            raise BridgeUnavailable("no token file")
        try:
            sock = protocol.connect_unix(protocol.socket_path(directory), timeout=5)
        except OSError as e:
            raise BridgeUnavailable(f"cannot connect: {e}") from None
        request_id = next(self._ids)
        with sock:
            sock.settimeout(timeout)
            try:
                protocol.send_message(sock, {"id": request_id, "token": token, "command": command, "params": params or {}})
                response = protocol.recv_message(sock)
            except socket.timeout:
                raise BridgeUnavailable(f"Blender did not answer within {timeout:g}s (timed out)") from None
            except (protocol.ConnectionClosed, OSError):
                raise BridgeUnavailable("Blender closed the connection (the bridge was restarted or the token is stale)") from None
        if response.get("ok"):
            return response.get("result") or {}
        raise BridgeCommandError(response.get("error"))


def build_server(bridge, root=None):
    root = Path(root or os.environ.get(ROOT_ENV) or Path.home() / "projects").expanduser()
    mcp = MCPServer(
        "blendsock",
        instructions=(
            "Controls the user's open Blender session. Inspect with scene_info/object_info, "
            "model with run_python (bpy), check results with viewport_screenshot. "
            f"Files for export_glb/import_model must be absolute paths under {root}."
        ),
    )

    async def call(command, params=None, timeout=DEFAULT_TIMEOUT_S):
        try:
            return await anyio.to_thread.run_sync(lambda: bridge.call(command, params or {}, timeout))
        except BridgeUnavailable as e:
            raise ToolError(f"{START_HINT} ({e})") from None
        except BridgeCommandError as e:
            raise ToolError(str(e)) from None

    def checked_path(raw, suffixes, must_exist, overwrite=False):
        try:
            return protocol.validate_user_path(raw, root, suffixes, must_exist=must_exist, overwrite=overwrite)
        except protocol.PathError as e:
            raise ToolError(str(e)) from None

    @mcp.tool(description="List the objects in the current Blender scene with transforms, plus active and selected objects.")
    async def scene_info() -> dict:
        return await call("scene_info")

    @mcp.tool(description="Details of one object: dimensions, vertex/face counts, materials, modifiers, parent and children.")
    async def object_info(name: str) -> dict:
        return await call("object_info", {"name": name})

    @mcp.tool(description=(
        "Run Python in Blender (bpy is imported). Returns printed output. "
        "Each run is one undo step. timeout_s only stops waiting; it cannot interrupt the script."
    ))
    async def run_python(code: str, timeout_s: float = 60.0) -> str:
        if not 1 <= timeout_s <= 600:
            raise ToolError("timeout_s must be between 1 and 600")
        result = await call("run_python", {"code": code, "timeout_s": float(timeout_s)}, timeout=timeout_s + 5)
        return result.get("output") or "(no output)"

    @mcp.tool(description="PNG screenshot of the 3D viewport, longest side scaled to max_size pixels.")
    async def viewport_screenshot(max_size: int = 1024) -> Image:
        if not 128 <= max_size <= 2048:
            raise ToolError("max_size must be between 128 and 2048")
        result = await call("viewport_screenshot", {"max_size": max_size})
        return Image(data=base64.b64decode(result["png_base64"]), format="png")

    @mcp.tool(description=f"Export the scene (or the selection) to a .glb file under {root}.")
    async def export_glb(path: str, selection_only: bool = False, apply_modifiers: bool = True, overwrite: bool = False) -> dict:
        target = checked_path(path, EXPORT_SUFFIXES, must_exist=False, overwrite=overwrite)
        target.parent.mkdir(parents=True, exist_ok=True)
        return await call(
            "export_glb",
            {"path": str(target), "selection_only": selection_only, "apply_modifiers": apply_modifiers},
            timeout=120,
        )

    @mcp.tool(description=f"Import a .glb, .gltf, .fbx or .obj file under {root}. Returns the new object names.")
    async def import_model(path: str) -> dict:
        source = checked_path(path, IMPORT_SUFFIXES, must_exist=True)
        return await call("import_model", {"path": str(source)}, timeout=120)

    return mcp


def main():
    build_server(BridgeClient()).run()
