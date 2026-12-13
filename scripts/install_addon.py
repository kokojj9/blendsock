"""Copy the Blendsock addon into Blender's user addons folder.

    uv run python scripts/install_addon.py              # asks Blender where its addons folder is
    uv run python scripts/install_addon.py --target DIR # install into DIR instead

protocol.py is copied from src/ so the addon always matches the MCP server.
Enable the addon afterwards in Blender: Edit > Preferences > Add-ons > "Blendsock".
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON_SRC = ROOT / "addon" / "blendsock"
PROTOCOL_SRC = ROOT / "src" / "blendsock" / "protocol.py"
DEFAULT_BLENDER = "/Applications/Blender.app/Contents/MacOS/Blender"


def blender_addons_dir(blender):
    expr = "import bpy; print('ADDONS=' + bpy.utils.user_resource('SCRIPTS', path='addons', create=True))"
    out = subprocess.run([blender, "-b", "--factory-startup", "--python-expr", expr],
                         capture_output=True, text=True, timeout=120).stdout
    for line in out.splitlines():
        if line.startswith("ADDONS="):
            return Path(line[len("ADDONS="):])
    raise SystemExit(f"could not ask {blender} for its addons folder")


def install(target):
    if not target.is_dir():
        print(f"error: target folder does not exist: {target}", file=sys.stderr)
        return 1
    dest = target / "blendsock"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(ADDON_SRC, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(PROTOCOL_SRC, dest / "protocol.py")
    print(f"installed to {dest}")
    print("Enable it in Blender: Edit > Preferences > Add-ons > Blendsock, then press Start in the 3D view sidebar (N) > Blendsock.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", type=Path, help="addons folder to install into")
    parser.add_argument("--blender", default=os.environ.get("BLENDER_BIN", DEFAULT_BLENDER), help="Blender executable")
    args = parser.parse_args()
    return install(args.target or blender_addons_dir(args.blender))


if __name__ == "__main__":
    sys.exit(main())
