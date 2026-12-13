import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install_addon.py"


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def test_installs_addon_package_into_target(tmp_path):
    result = run("--target", str(tmp_path))
    assert result.returncode == 0, result.stderr
    installed = tmp_path / "blendsock"
    assert (installed / "__init__.py").read_bytes() == (ROOT / "addon" / "blendsock" / "__init__.py").read_bytes()
    assert (installed / "protocol.py").read_bytes() == (ROOT / "src" / "blendsock" / "protocol.py").read_bytes()


def test_reinstall_replaces_previous_copy(tmp_path):
    stale = tmp_path / "blendsock"
    stale.mkdir()
    (stale / "leftover.py").write_text("old")
    assert run("--target", str(tmp_path)).returncode == 0
    assert not (stale / "leftover.py").exists()
    assert not any(p.name == "__pycache__" for p in stale.rglob("*"))


def test_refuses_missing_target(tmp_path):
    result = run("--target", str(tmp_path / "missing"))
    assert result.returncode != 0
    assert "does not exist" in result.stderr
