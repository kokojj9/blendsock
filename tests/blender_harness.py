"""Runs inside a headless Blender: loads the addon and serves bridge requests.

Usage: Blender -b --factory-startup --python tests/blender_harness.py -- <addon_parent_dir> <bridge_dir>

Headless Blender has no event loop, so timers never fire; this script pumps the
command queue itself until <bridge_dir>/stop appears (or a 120 s safety limit).
"""

import sys
import time
from pathlib import Path

args = sys.argv[sys.argv.index("--") + 1:]
addon_parent, bridge_dir = Path(args[0]), Path(args[1])
sys.path.insert(0, str(addon_parent))

import blendsock  # noqa: E402  (the addon package)

blendsock.register()
blendsock.server._directory_override = bridge_dir
blendsock.server.start()

deadline = time.monotonic() + 120
stop_file = bridge_dir / "stop"
while not stop_file.exists() and time.monotonic() < deadline:
    blendsock.server.process_pending()
    time.sleep(0.01)

blendsock.unregister()
print("HARNESS_DONE")
