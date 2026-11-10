"""PC 客户端 Cookie 导入模块的离线测试。"""

from __future__ import annotations

import hashlib
import os
import sqlite3

import pytest

from console.pc_session import (
    PCSessionError,
    _decrypt_v10,
    decrypt_cookie_db,
    uid_from_cookies,
)


def _make_db(path, host: str, name: str, value: str, key: bytes) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    plain = hashlib.sha256(host.encode()).digest() + value.encode()
    enc = b"v10" + nonce + AESGCM(key).encrypt(nonce, plain, None)
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, encrypted_value BLOB)")
    con.execute("INSERT INTO cookies VALUES (?,?,?)", (host, name, enc))
    con.commit()
    con.close()


def test_decrypt_v10_with_domain_hash(tmp_path):
    key = os.urandom(32)
    db = tmp_path / "Cookies"
    _make_db(db, ".douyin.com", "sessionid", "abc123", key)
    out = decrypt_cookie_db(db, key)
    assert out["sessionid"] == "abc123"


def test_decrypt_rejects_v20():
    with pytest.raises(PCSessionError):
        _decrypt_v10(b"v20" + b"\x00" * 40, os.urandom(32), ".douyin.com")


def test_decrypt_v10_without_domain_hash_is_ignored(tmp_path):
    # 旧 CBC 格式/裸值不应被误当成 v10
    key = os.urandom(32)
    db = tmp_path / "Cookies"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, encrypted_value BLOB)")
    con.execute("INSERT INTO cookies VALUES (?,?,?)",
                (".douyin.com", "sessionid", b"plain-value"))
    con.commit()
    con.close()
    assert decrypt_cookie_db(db, key) == {}


def test_uid_from_cookies_prefers_explicit_uid():
    assert uid_from_cookies({"uid": "78385063547"}) == "78385063547"


# ---------------------------------------------------------------------------
# read_pc_cookies_any: 活库锁定/缺 sessionid 时回退最新快照 (W4b)
# ---------------------------------------------------------------------------
def test_read_pc_cookies_any_falls_back_to_snapshot(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from console.pc_session import (PCSessionError, read_pc_cookies_any,
                                    read_pc_cookies)

    key = os.urandom(32)
    base = tmp_path / "fakeapp"
    (base / "Network").mkdir(parents=True)
    # os_crypt key 离线伪造不了 (真解密要 DPAPI), 测试聚焦「回退快照」
    # 分支本身, _os_crypt_key 直接打桩; Local State 只需存在。
    monkeypatch.setattr("console.pc_session._os_crypt_key", lambda _ls: key)
    (base / "Local State").write_text(
        '{"os_crypt": {"encrypted_key": "stub"}}', encoding="utf-8")

    def _write_db(path, cookies_map):
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT,"
                    " encrypted_value BLOB)")
        for name, value in cookies_map.items():
            nonce = os.urandom(12)
            plain = hashlib.sha256(b".douyin.com").digest() + value.encode()
            enc = b"v10" + nonce + AESGCM(key).encrypt(nonce, plain, None)
            con.execute("INSERT INTO cookies VALUES (?,?,?)",
                        (".douyin.com", name, enc))
        con.commit()
        con.close()

    # 活库存在但没有 sessionid; 快照有 → 应回退最新快照
    _write_db(base / "Network" / "Cookies", {"ttwid": "tt"})
    older = base / "Network" / "Cookies.bak_1111111111"
    newer = base / "Network" / "Cookies.bak_2222222222"
    _write_db(older, {"sessionid": "older-sid"})
    _write_db(newer, {"sessionid": "newer-sid"})
    src = read_pc_cookies_any(str(base))
    assert src["source"] == "snapshot:Cookies.bak_2222222222"
    assert src["cookies"]["sessionid"] == "newer-sid"
    # 严格版 read_pc_cookies 语义不变: 只看活库, 活库没 sessionid 就报错
    with pytest.raises(PCSessionError):
        read_pc_cookies(str(base))


def test_read_pc_cookies_any_no_lib_raises(tmp_path, monkeypatch):
    from console.pc_session import PCSessionError, read_pc_cookies_any
    key = os.urandom(32)
    monkeypatch.setattr(
        "console.pc_session._os_crypt_key", lambda _ls: key)
    base = tmp_path / "empty"
    (base / "Network").mkdir(parents=True)
    (base / "Local State").write_text(
        '{"os_crypt": {"encrypted_key": "x"}}', encoding="utf-8")
    with pytest.raises(PCSessionError):
        read_pc_cookies_any(str(base))
