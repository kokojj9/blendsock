"""Blendsock: lets a local MCP server drive this Blender session.

Listens on a unix socket (owner-only) only while the user has pressed Start,
checks a per-start token on every request, and runs each command on Blender's
main thread through a timer. No network access of any kind.
"""

bl_info = {
    "name": "Blendsock",
    "author": "kokojj9",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar > Blendsock",
    "description": "Lets Claude Code drive this Blender session over a unix socket (token, manual start)",
    "category": "Development",
}

import atexit
import base64
import contextlib
import io
import os
import queue
import shutil
import socket
import tempfile
import threading
import traceback
from pathlib import Path

import bpy

from . import protocol

DEFAULT_TIMEOUT_S = 30.0
FILE_TIMEOUT_S = 120.0
REQUEST_READ_TIMEOUT_S = 10.0
POLL_INTERVAL_S = 0.02
MAX_OUTPUT_CHARS = 50_000
MAX_LISTED_OBJECTS = 500


class CommandError(Exception):
    """A command failed in a way worth reporting with a type and optional traceback."""

    def __init__(self, kind, message, tb=None):
        super().__init__(message)
        self.kind = kind
        self.tb = tb


# ---- commands (main thread only) ----

def _vec(v, digits=4):
    return [round(float(x), digits) for x in v]


def _window_override():
    """A context override with a window, so operators that poll for a screen work from a timer."""
    wm = bpy.context.window_manager
    if wm and wm.windows:
        window = wm.windows[0]
        return bpy.context.temp_override(window=window, screen=window.screen)
    return contextlib.nullcontext()


def _undo_push(message):
    if bpy.app.background:
        return
    try:
        with _window_override():
            bpy.ops.ed.undo_push(message=message)
    except Exception as e:
        print(f"Blendsock: undo push failed: {e}")


def cmd_scene_info(params):
    scene = bpy.context.scene
    objects = list(scene.objects)
    listed = []
    for obj in objects[:MAX_LISTED_OBJECTS]:
        listed.append({
            "name": obj.name,
            "type": obj.type,
            "location": _vec(obj.location),
            "rotation_deg": _vec((r * 57.29577951308232 for r in obj.rotation_euler), 2),
            "scale": _vec(obj.scale),
            "visible": obj.visible_get(),
            "parent": obj.parent.name if obj.parent else None,
        })
    active = bpy.context.view_layer.objects.active
    return {
        "scene": scene.name,
        "unit_system": scene.unit_settings.system,
        "unit_scale": scene.unit_settings.scale_length,
        "frame": scene.frame_current,
        "object_count": len(objects),
        "truncated": len(objects) > MAX_LISTED_OBJECTS,
        "objects": listed,
        "active": active.name if active else None,
        "selected": [o.name for o in objects if o.select_get()],
    }


def cmd_object_info(params):
    name = params.get("name")
    obj = bpy.data.objects.get(name) if isinstance(name, str) else None
    if obj is None:
        raise CommandError("KeyError", f"no object named {name!r}")
    info = {
        "name": obj.name,
        "type": obj.type,
        "location": _vec(obj.location),
        "rotation_deg": _vec((r * 57.29577951308232 for r in obj.rotation_euler), 2),
        "scale": _vec(obj.scale),
        "dimensions": _vec(obj.dimensions),
        "parent": obj.parent.name if obj.parent else None,
        "children": [c.name for c in obj.children],
        "collections": [c.name for c in obj.users_collection],
        "materials": [s.material.name for s in obj.material_slots if s.material],
        "modifiers": [{"name": m.name, "type": m.type} for m in obj.modifiers],
    }
    if obj.type == "MESH":
        mesh = obj.data
        info["mesh"] = {"vertices": len(mesh.vertices), "edges": len(mesh.edges), "faces": len(mesh.polygons)}
    return info


def cmd_run_python(params):
    code = params.get("code")
    if not isinstance(code, str):
        raise CommandError("ValueError", "code must be a string")
    buffer = io.StringIO()
    namespace = {"bpy": bpy, "__name__": "__blendsock__"}
    try:
        compiled = compile(code, "<blendsock>", "exec")
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            exec(compiled, namespace)
    except Exception as e:
        tb = traceback.format_exc()
        output = buffer.getvalue()[-MAX_OUTPUT_CHARS:]
        raise CommandError(type(e).__name__, str(e), tb + (f"\n--- output before the error ---\n{output}" if output else ""))
    finally:
        _undo_push("Blendsock: run_python")
    output = buffer.getvalue()
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS] + f"\n... [{len(output) - MAX_OUTPUT_CHARS} more characters cut]"
    return {"output": output}


def _find_view3d():
    wm = bpy.context.window_manager
    for window in (wm.windows if wm else []):
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                if region:
                    return window, area, region
    return None


def cmd_viewport_screenshot(params):
    max_size = int(params.get("max_size", 1024))
    if bpy.app.background:
        raise CommandError("RuntimeError", "viewport screenshots need Blender's window; Blender is running without one")
    found = _find_view3d()
    if not found:
        raise CommandError("RuntimeError", "no 3D viewport is open")
    window, area, region = found
    tmpdir = tempfile.mkdtemp(prefix="blendsock-")
    path = os.path.join(tmpdir, "viewport.png")
    image = None
    try:
        with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
            bpy.ops.screen.screenshot_area(filepath=path)
        image = bpy.data.images.load(path)
        width, height = image.size
        scale = min(1.0, max_size / max(width, height))
        if scale < 1.0:
            width, height = max(1, round(width * scale)), max(1, round(height * scale))
            image.scale(width, height)
            image.filepath_raw = path
            image.file_format = "PNG"
            image.save()
        data = Path(path).read_bytes()
        return {"png_base64": base64.b64encode(data).decode("ascii"), "width": width, "height": height}
    finally:
        if image is not None:
            bpy.data.images.remove(image)
        shutil.rmtree(tmpdir, ignore_errors=True)


def cmd_export_glb(params):
    path = params.get("path")
    if not isinstance(path, str) or not path.lower().endswith(".glb"):
        raise CommandError("ValueError", "path must end with .glb")
    bpy.ops.export_scene.gltf(
        filepath=path,
        export_format="GLB",
        use_selection=bool(params.get("selection_only", False)),
        export_apply=bool(params.get("apply_modifiers", True)),
        check_existing=False,
    )
    return {"path": path, "bytes": os.path.getsize(path)}


def cmd_import_model(params):
    path = params.get("path")
    suffix = Path(path).suffix.lower() if isinstance(path, str) else ""
    importers = {
        ".glb": lambda p: bpy.ops.import_scene.gltf(filepath=p),
        ".gltf": lambda p: bpy.ops.import_scene.gltf(filepath=p),
        ".fbx": lambda p: bpy.ops.import_scene.fbx(filepath=p),
        ".obj": lambda p: bpy.ops.wm.obj_import(filepath=p),
    }
    if suffix not in importers:
        raise CommandError("ValueError", "only .glb, .gltf, .fbx and .obj files can be imported")
    before = set(bpy.data.objects.keys())
    importers[suffix](path)
    _undo_push("Blendsock: import_model")
    return {"objects": sorted(set(bpy.data.objects.keys()) - before)}


COMMANDS = {
    "scene_info": cmd_scene_info,
    "object_info": cmd_object_info,
    "run_python": cmd_run_python,
    "viewport_screenshot": cmd_viewport_screenshot,
    "export_glb": cmd_export_glb,
    "import_model": cmd_import_model,
}


def _wait_seconds(command, params):
    if command == "run_python":
        try:
            return float(params.get("timeout_s", 60.0))
        except (TypeError, ValueError):
            return 60.0
    if command in ("export_glb", "import_model"):
        return FILE_TIMEOUT_S
    return DEFAULT_TIMEOUT_S


# ---- socket server ----

class _Job:
    def __init__(self, request_id, command, params):
        self.request_id = request_id
        self.command = command
        self.params = params
        self.done = threading.Event()
        self.response = None


class BridgeServer:
    def __init__(self, directory=None):
        self._directory_override = directory
        self.directory = None
        self._listener = None
        self._thread = None
        self._token = None
        self._jobs = queue.Queue()
        self._running = False

    @property
    def running(self):
        return self._running

    @property
    def socket_path(self):
        return protocol.socket_path(self.directory) if self.directory else None

    def start(self):
        if self._running:
            return
        directory = protocol.prepare_bridge_dir(self._directory_override or protocol.bridge_dir())
        path = protocol.socket_path(directory)
        if path.exists() or path.is_symlink():
            if not protocol.is_socket(path):
                raise RuntimeError(f"{path} exists and is not a socket")
            try:
                protocol.connect_unix(path, timeout=0.5).close()
            except OSError:
                protocol.remove_quietly(path)  # stale socket from a crashed session
            else:
                raise RuntimeError("another Blender already has the bridge running")

        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            listener.bind(str(path))
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)
        listener.listen(1)

        self.directory = directory
        self._listener = listener
        self._token = protocol.new_token()
        protocol.write_token(directory, self._token)
        self._running = True
        self._thread = threading.Thread(target=self._accept_loop, name="blendsock", daemon=True)
        self._thread.start()
        if not bpy.app.timers.is_registered(self._pump):
            bpy.app.timers.register(self._pump, first_interval=POLL_INTERVAL_S, persistent=True)
        print(f"Blendsock: listening on {path}")

    def stop(self):
        if not self._running:
            return
        self._running = False
        with contextlib.suppress(OSError):
            self._listener.close()
        self._listener = None
        if bpy.app.timers.is_registered(self._pump):
            bpy.app.timers.unregister(self._pump)
        protocol.remove_quietly(protocol.socket_path(self.directory))
        if protocol.read_token(self.directory) == self._token:
            protocol.remove_quietly(protocol.token_path(self.directory))
        self._token = None
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
            job.response = {"id": job.request_id, "ok": False, "error": {"type": "Stopped", "message": "the bridge was stopped"}}
            job.done.set()
        print("Blendsock: stopped")

    # socket thread
    def _accept_loop(self):
        while self._running:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                break
            with conn:
                try:
                    self._serve(conn)
                except Exception as e:
                    print(f"Blendsock: connection error: {e}")

    def _serve(self, conn):
        conn.settimeout(REQUEST_READ_TIMEOUT_S)
        try:
            request = protocol.recv_message(conn)
        except (protocol.ProtocolError, protocol.ConnectionClosed, OSError):
            return
        if not protocol.token_matches(self._token, request.get("token")):
            return  # drop without a reply
        request_id = request.get("id")
        command = request.get("command")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        if command not in COMMANDS:
            protocol.send_message(conn, {"id": request_id, "ok": False, "error": {"type": "UnknownCommand", "message": f"unknown command {command!r}"}})
            return
        job = _Job(request_id, command, params)
        self._jobs.put(job)
        if job.done.wait(_wait_seconds(command, params)):
            response = job.response
        else:
            response = {"id": request_id, "ok": False, "error": {
                "type": "Timeout",
                "message": "Blender did not finish in time; the command may still be running there",
            }}
        conn.settimeout(REQUEST_READ_TIMEOUT_S)
        protocol.send_message(conn, response)

    # main thread
    def process_pending(self):
        """Run queued commands. Called by the timer, or directly by the headless test harness."""
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                return
            try:
                result = COMMANDS[job.command](job.params)
                job.response = {"id": job.request_id, "ok": True, "result": result}
            except CommandError as e:
                job.response = {"id": job.request_id, "ok": False, "error": {"type": e.kind, "message": str(e), "traceback": e.tb}}
            except Exception as e:
                job.response = {"id": job.request_id, "ok": False, "error": {"type": type(e).__name__, "message": str(e)}}
            job.done.set()

    def _pump(self):
        if not self._running:
            return None
        self.process_pending()
        return POLL_INTERVAL_S


server = BridgeServer()


# ---- UI ----

class BRIDGE_OT_start(bpy.types.Operator):
    bl_idname = "blendsock.start"
    bl_label = "Start"
    bl_description = "Let Claude Code control this Blender session until you press Stop"

    def execute(self, context):
        try:
            server.start()
        except Exception as e:
            self.report({"ERROR"}, f"Could not start the bridge: {e}")
            return {"CANCELLED"}
        return {"FINISHED"}


class BRIDGE_OT_stop(bpy.types.Operator):
    bl_idname = "blendsock.stop"
    bl_label = "Stop"
    bl_description = "Close the bridge socket and delete its token"

    def execute(self, context):
        server.stop()
        return {"FINISHED"}


class BRIDGE_PT_panel(bpy.types.Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Blendsock"
    bl_label = "Blendsock"

    def draw(self, context):
        layout = self.layout
        if server.running:
            layout.label(text="Running: Claude can run Python here", icon="CHECKMARK")
            layout.operator(BRIDGE_OT_stop.bl_idname, icon="CANCEL")
        else:
            layout.label(text="Stopped", icon="RADIOBUT_OFF")
            layout.operator(BRIDGE_OT_start.bl_idname, icon="PLAY")


_classes = (BRIDGE_OT_start, BRIDGE_OT_stop, BRIDGE_PT_panel)
_atexit_registered = False


def register():
    global _atexit_registered
    for cls in _classes:
        bpy.utils.register_class(cls)
    if not _atexit_registered:
        atexit.register(server.stop)
        _atexit_registered = True


def unregister():
    server.stop()
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
