# -*- coding: utf-8 -*-
"""DeepSeek 网页端 PoW (DeepSeekHashV1) 求解器。

协议（已通过 HAR 数据验证）:
  1. POST /api/v0/chat/create_pow_challenge  {"target_path": "/api/v0/chat/completion"}
     返回 challenge 对象: {algorithm, challenge, salt, signature, difficulty, expire_at, ...}
  2. 构造 prefix = f"{salt}_{expire_at}_"
  3. 从 nonce=0 递增, 找到最小 nonce 使
         wasm_keccak(prefix + str(nonce)) 的 hex 输出 == challenge (hex 字符串)
  4. x-ds-pow-response 头 = base64({"algorithm","challenge","salt","answer"})

注意: wasm 内部的 keccak 是自定义变体(与标准 keccak256/sha3-256 输出不同),
因此必须加载官方 sha3_wasm_bg.wasm 求解, 不能使用 hashlib/pycryptodome。
官方 wasm: sha256=b3fca8cc072c1defbd60c02266a8e48bd307a1804aaff4314900aea720e72f7d
           md5   =fa5f90dcec4f33f638ee3709239c4d77  (与 HAR etag 一致)
"""
from __future__ import annotations

import base64
import json
import os
import struct
import threading

try:
    from wasmtime import Store, Module, Instance
except ImportError:  # pragma: no cover
    Store = Module = Instance = None  # type: ignore


class PoWUnavailable(RuntimeError):
    """缺少 wasmtime 或 wasm 文件；由调用方转成可读错误，不杀进程。"""


def _require_wasmtime():
    if Store is None:
        raise PoWUnavailable(
            "缺少依赖 wasmtime，无法计算 DeepSeek PoW；请安装: pip install wasmtime")


_WASM_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sha3_wasm_bg.wasm")


class WASMSolver:
    """线程安全的 wasm PoW 求解器(复用实例, 避免反复编译)。"""

    def __init__(self, wasm_path: str = _WASM_PATH):
        _require_wasmtime()
        if not os.path.exists(wasm_path):
            raise PoWUnavailable("缺少 PoW wasm 文件: %s" % wasm_path)
        self._lock = threading.Lock()
        self._store = Store()
        module = Module.from_file(self._store.engine, wasm_path)
        instance = Instance(self._store, module, [])
        exports = instance.exports(self._store)
        self._memory = exports["memory"]
        self._wasm_solve = exports["wasm_solve"]
        self._add_stack = exports["__wbindgen_add_to_stack_pointer"]
        self._malloc = exports["__wbindgen_export_0"]
        self._free = exports["__wbindgen_export_2"]
        # wasm_deepseek_hash_v1: 单独哈希函数(用于校验/调试)
        self._hash = exports["wasm_deepseek_hash_v1"]

    # ---------- 内部 ----------
    def _encode(self, data: bytes) -> tuple[int, int]:
        ptr = self._malloc(self._store, len(data), 1)
        mem = self._memory.data_ptr(self._store)
        for i, b in enumerate(data):
            mem[ptr + i] = b
        return ptr, len(data)

    def _solve_raw(self, challenge: str, prefix: str, difficulty: float) -> int | None:
        with self._lock:
            sp = self._add_stack(self._store, -16)
            try:
                ch_ptr, ch_len = self._encode(challenge.encode("utf-8"))
                pfx_ptr, pfx_len = self._encode(prefix.encode("utf-8"))
                self._wasm_solve(self._store, sp, ch_ptr, ch_len, pfx_ptr, pfx_len, float(difficulty))
                mem = self._memory.data_ptr(self._store)
                status = struct.unpack("<i", bytes(mem[sp:sp + 4]))[0]
                if status == 0:
                    return None
                return int(struct.unpack("<d", bytes(mem[sp + 8:sp + 16]))[0])
            finally:
                self._add_stack(self._store, 16)

    def hash_hex(self, data: bytes) -> str:
        """调用 wasm_deepseek_hash_v1, 返回 32 字节哈希的 hex 字符串(64 字符)。"""
        with self._lock:
            sp = self._add_stack(self._store, -16)
            bufptr = 0
            buflen = 0
            try:
                inp, ln = self._encode(data)
                self._hash(self._store, sp, inp, ln)
                mem = self._memory.data_ptr(self._store)
                bufptr = struct.unpack("<I", bytes(mem[sp:sp + 4]))[0]
                buflen = struct.unpack("<I", bytes(mem[sp + 4:sp + 8]))[0]
                return bytes(mem[bufptr:bufptr + buflen]).decode("utf-8")
            finally:
                if bufptr and buflen:
                    self._free(self._store, bufptr, buflen, 1)
                self._add_stack(self._store, 16)

    # ---------- 对外 ----------
    def solve(self, challenge: str, salt: str, expire_at: int, difficulty: int = 144000) -> int:
        """求解 DeepSeekHashV1, 返回 answer(nonce)。"""
        prefix = f"{salt}_{expire_at}_"
        answer = self._solve_raw(challenge, prefix, float(difficulty))
        if answer is None:
            raise RuntimeError("PoW 求解失败: wasm 未找到解")
        return answer

    def pow_header(self, challenge: str, salt: str, expire_at: int,
                   difficulty: int = 144000, signature: str = "", target_path: str = "") -> str:
        """求解并生成 x-ds-pow-response 头的完整 base64 值。"""
        answer = self.solve(challenge, salt, expire_at, difficulty)
        payload = {
            "algorithm": "DeepSeekHashV1",
            "challenge": challenge,
            "salt": salt,
            "answer": answer,
        }
        if signature:
            payload["signature"] = signature
        if target_path:
            payload["target_path"] = target_path
        return base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


# 全局单例
_solver: WASMSolver | None = None
_solver_lock = threading.Lock()


def get_solver() -> WASMSolver:
    global _solver
    with _solver_lock:
        if _solver is None:
            _solver = WASMSolver()
        return _solver


if __name__ == "__main__":
    # 用 HAR 抓取的真实数据自检
    cases = [
        # (challenge, salt, expire_at, 期望 answer)
        ("13551ed92357015e21f803489dcea0f807d9e67f16b577499f5eb40ca5a0a79d",
         "ebf0613a4819141dfbe8", 1786820226224, 58998),
        ("394fc96f037046b415e79220ad3f306da6bc65bc9c17adf4db63faf897fb4901",
         "6db88bca145d9d40b5b7", 1786820279429, 6029),
        ("b5f2fe7562cabb88de62fdb97f89a5291c2313383edd4bcfa20e139560f2b0c1",
         "a559176e1357d7b50d9e", 1786820164902, 88002),
        ("aba39e536ee3da04d6b6a26648574f8367cd55488938bb06e0798303b0fb2fc7",
         "fe93abd6992e9fa19e39", 1786820058062, 7484),
    ]
    s = get_solver()
    ok = True
    for ch, sa, exp, want in cases:
        try:
            got = s.solve(ch, sa, exp)
            status = "OK" if got == want else "FAIL"
            if got != want:
                ok = False
            print(f"[{status}] challenge={ch[:16]}... 期望={want} 实际={got}")
        except Exception as e:
            ok = False
            print(f"[ERR] challenge={ch[:16]}... {e}")
    # 单独哈希自检
    h = s.hash_hex(b"abc")
    print("wasm hash('abc') =", h)
    print("自检", "全部通过" if ok else "存在失败")
