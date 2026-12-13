import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = [ROOT / "src" / "blendsock", ROOT / "addon" / "blendsock", ROOT / "scripts"]

FORBIDDEN_MODULES = {"urllib", "requests", "httpx", "http", "aiohttp", "ftplib", "smtplib", "telnetlib", "xmlrpc", "websockets"}
FORBIDDEN_NAMES = {"AF_INET", "AF_INET6", "create_connection", "create_server"}


def python_files():
    for d in SOURCE_DIRS:
        yield from sorted(d.rglob("*.py"))


def test_addon_protocol_is_an_exact_copy():
    src = (ROOT / "src" / "blendsock" / "protocol.py").read_bytes()
    addon = (ROOT / "addon" / "blendsock" / "protocol.py").read_bytes()
    assert src == addon, "copy src/blendsock/protocol.py to addon/blendsock/protocol.py"


def test_no_network_modules_or_tcp_sockets():
    offenders = []
    for path in python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
            else:
                mods = []
            for mod in mods:
                if mod.split(".")[0] in FORBIDDEN_MODULES:
                    offenders.append(f"{path.name}: import {mod}")
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}:{node.lineno}: {node.attr}")
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}:{node.lineno}: {node.id}")
    assert offenders == []


def test_source_files_exist():
    assert (ROOT / "addon" / "blendsock" / "__init__.py").is_file()
    assert any(python_files())
