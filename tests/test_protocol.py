import os
import socket
import stat
import struct

import pytest

from blendsock import protocol as p


def socket_pair():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    a.settimeout(2)
    b.settimeout(2)
    return a, b


# ---- framing ----

def test_message_round_trips_through_a_socket():
    a, b = socket_pair()
    msg = {"id": 1, "command": "scene_info", "params": {"name": "소파"}}
    a.sendall(p.encode_message(msg))
    assert p.recv_message(b) == msg


def test_encode_prefixes_big_endian_length():
    data = p.encode_message({"a": 1})
    (length,) = struct.unpack(">I", data[:4])
    assert length == len(data) - 4


def test_encode_rejects_messages_over_the_limit():
    with pytest.raises(p.ProtocolError):
        p.encode_message({"blob": "x" * (p.MAX_MESSAGE_BYTES + 1)})


def test_recv_rejects_declared_length_over_the_limit():
    a, b = socket_pair()
    a.sendall(struct.pack(">I", p.MAX_MESSAGE_BYTES + 1))
    with pytest.raises(p.ProtocolError):
        p.recv_message(b)


def test_recv_rejects_invalid_json_and_non_objects():
    a, b = socket_pair()
    for payload in (b"{not json", b"[1, 2]"):
        a.sendall(struct.pack(">I", len(payload)) + payload)
        with pytest.raises(p.ProtocolError):
            p.recv_message(b)


def test_recv_raises_connection_closed_on_eof():
    a, b = socket_pair()
    a.close()
    with pytest.raises(p.ConnectionClosed):
        p.recv_message(b)


def test_recv_raises_connection_closed_on_truncated_frame():
    a, b = socket_pair()
    a.sendall(struct.pack(">I", 10) + b"abc")
    a.close()
    with pytest.raises(p.ConnectionClosed):
        p.recv_message(b)


# ---- tokens ----

def test_new_tokens_are_long_and_unique():
    t1, t2 = p.new_token(), p.new_token()
    assert t1 != t2
    assert len(t1) >= 40


def test_token_matches_only_identical_strings():
    t = p.new_token()
    assert p.token_matches(t, t)
    assert not p.token_matches(t, t[:-1] + ("A" if t[-1] != "A" else "B"))
    assert not p.token_matches(t, None)
    assert not p.token_matches(t, 123)
    assert not p.token_matches("", "")


# ---- bridge directory, token file ----

def test_prepare_bridge_dir_is_private(tmp_path):
    d = tmp_path / "bridge"
    p.prepare_bridge_dir(d)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    os.chmod(d, 0o755)
    p.prepare_bridge_dir(d)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_token_file_is_owner_only_and_round_trips(tmp_path):
    p.prepare_bridge_dir(tmp_path)
    p.write_token(tmp_path, "secret-token")
    f = p.token_path(tmp_path)
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert p.read_token(tmp_path) == "secret-token"


def test_read_token_returns_none_when_missing(tmp_path):
    assert p.read_token(tmp_path) is None


def test_bridge_dir_honours_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("BLENDSOCK_DIR", str(tmp_path))
    assert p.bridge_dir() == tmp_path
    monkeypatch.delenv("BLENDSOCK_DIR")
    assert p.bridge_dir().name == "Blendsock"


# ---- user paths ----

def test_validate_path_accepts_new_file_inside_root(tmp_path):
    out = p.validate_user_path(str(tmp_path / "models" / "sofa.glb"), tmp_path, {".glb"}, must_exist=False)
    assert out == (tmp_path / "models" / "sofa.glb").resolve()


def test_validate_path_rejects_outside_root_and_traversal(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    for bad in (str(tmp_path / "other.glb"), str(root / ".." / "escape.glb"), "/etc/passwd.glb"):
        with pytest.raises(p.PathError):
            p.validate_user_path(bad, root, {".glb"}, must_exist=False)


def test_validate_path_rejects_symlink_escaping_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(p.PathError):
        p.validate_user_path(str(root / "link" / "a.glb"), root, {".glb"}, must_exist=False)


def test_validate_path_rejects_wrong_suffix_and_relative_paths(tmp_path):
    with pytest.raises(p.PathError):
        p.validate_user_path(str(tmp_path / "scene.blend"), tmp_path, {".glb", ".fbx"}, must_exist=False)
    with pytest.raises(p.PathError):
        p.validate_user_path("relative/a.glb", tmp_path, {".glb"}, must_exist=False)


def test_validate_path_existence_and_overwrite_rules(tmp_path):
    f = tmp_path / "a.glb"
    with pytest.raises(p.PathError):
        p.validate_user_path(str(f), tmp_path, {".glb"}, must_exist=True)
    f.write_bytes(b"x")
    assert p.validate_user_path(str(f), tmp_path, {".glb"}, must_exist=True) == f.resolve()
    with pytest.raises(p.PathError):
        p.validate_user_path(str(f), tmp_path, {".glb"}, must_exist=False, overwrite=False)
    assert p.validate_user_path(str(f), tmp_path, {".glb"}, must_exist=False, overwrite=True) == f.resolve()


def test_validate_path_suffix_is_case_insensitive(tmp_path):
    out = p.validate_user_path(str(tmp_path / "A.GLB"), tmp_path, {".glb"}, must_exist=False)
    assert out.name == "A.GLB"
