"""Wire protocol shared by the MCP server and the Blender addon.

Standard library only: Blender runs this file with its own Python, which has no
third-party packages. addon/blendsock/protocol.py must stay a byte-for-byte
copy (tests/test_layout.py checks it).

Frames are a 4-byte big-endian length followed by that many bytes of UTF-8 JSON
holding one object.
"""

import hmac
import json
import os
import secrets
import socket
import stat
import struct
from pathlib import Path

MAX_MESSAGE_BYTES = 32 * 1024 * 1024
_HEADER = struct.Struct(">I")

SOCKET_NAME = "blendsock.sock"
TOKEN_NAME = "token"
BRIDGE_DIR_ENV = "BLENDSOCK_DIR"


class ProtocolError(Exception):
    """The peer sent something that is not a valid frame."""


class ConnectionClosed(Exception):
    """The peer closed the connection before a full frame arrived."""


class PathError(ValueError):
    """A user-supplied file path is not allowed."""


# ---- framing ----

def encode_message(obj):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message is {len(body)} bytes, limit is {MAX_MESSAGE_BYTES}")
    return _HEADER.pack(len(body)) + body


def _recv_exact(sock, n):
    chunks = []
    remaining = n
    while remaining:
        chunk = sock.recv(min(remaining, 1024 * 1024))
        if not chunk:
            raise ConnectionClosed("connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_message(sock):
    (length,) = _HEADER.unpack(_recv_exact(sock, _HEADER.size))
    if length > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"declared length {length} exceeds limit {MAX_MESSAGE_BYTES}")
    body = _recv_exact(sock, length)
    try:
        obj = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise ProtocolError(f"invalid JSON: {e}") from None
    if not isinstance(obj, dict):
        raise ProtocolError("message must be a JSON object")
    return obj


def send_message(sock, obj):
    sock.sendall(encode_message(obj))


# ---- tokens ----

def new_token():
    return secrets.token_urlsafe(32)


def token_matches(expected, given):
    if not isinstance(expected, str) or not isinstance(given, str) or not expected:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), given.encode("utf-8"))


# ---- bridge directory ----

def bridge_dir():
    override = os.environ.get(BRIDGE_DIR_ENV)
    if override:
        return Path(override)
    return Path.home() / "Library" / "Application Support" / "Blendsock"


def socket_path(directory):
    return Path(directory) / SOCKET_NAME


def token_path(directory):
    return Path(directory) / TOKEN_NAME


def prepare_bridge_dir(directory):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    return directory


def write_token(directory, token):
    path = token_path(directory)
    tmp = path.with_name(TOKEN_NAME + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)


def read_token(directory):
    try:
        return token_path(directory).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def remove_quietly(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def is_socket(path):
    try:
        return stat.S_ISSOCK(os.lstat(path).st_mode)
    except OSError:
        return False


def connect_unix(path, timeout):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        raise
    return sock


# ---- user-supplied paths ----

def validate_user_path(raw, root, suffixes, must_exist, overwrite=False):
    """Resolve `raw` and check it is a file path under `root` with an allowed suffix.

    Guards against mistakes (writing outside the projects folder, clobbering a
    file), not against a hostile caller: run_python can touch any file anyway.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise PathError("path must be a non-empty string")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise PathError(f"path must be absolute: {raw}")
    resolved = candidate.resolve()
    root_resolved = Path(root).expanduser().resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise PathError(f"path must be inside {root_resolved}: {resolved}")
    if resolved.suffix.lower() not in {s.lower() for s in suffixes}:
        raise PathError(f"file type must be one of {sorted(suffixes)}: {resolved.name}")
    if resolved.is_dir():
        raise PathError(f"path is a directory: {resolved}")
    exists = resolved.exists()
    if must_exist and not exists:
        raise PathError(f"file not found: {resolved}")
    if not must_exist and exists and not overwrite:
        raise PathError(f"file already exists (pass overwrite=true to replace it): {resolved}")
    return resolved
