# -*- coding: utf-8 -*-
"""浏览器自动化证据体检、唯一元素守卫与只读批处理审计日志。

设计原则：
1. 操作前先做结构化页面体检（退登 / 验证码 / 无权限 / 选店铺或账户弹窗 / 正常业务页），
   绝不依赖盲目 sleep；
2. 点击或输入前强制唯一性断言（匹配数必须恰好为 1），防改版或多行误操作；
3. 批处理日志按 run_token 记录逐条尝试次数与脱敏诊断，仅用于展示审计，绝不可作为
   绕过权限或自动授权下一次提交的凭据。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .atomic_io import atomic_write_json

DOUYIN_EVIDENCE_JS = r"""() => {
  const vis = (e) => !!(e && e.getClientRects && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const controls = [...document.querySelectorAll('a,button,[role=tab],[role=button],input')].filter(vis);
  const labels = controls.map((e) => (e.innerText || e.getAttribute('aria-label') || e.placeholder || '').trim());
  const body = (document.body?.innerText || '').slice(0, 20000);
  const login = labels.some((s) => ['扫码登录', '验证码登录', '登录/注册', '获取验证码', '登录抖店'].includes(s))
    || controls.some((e) => e.tagName === 'INPUT' && e.type === 'password');
  const captcha = /请完成安全验证|拖动滑块|点击图中|人机验证/.test(body)
    || !!document.querySelector('[id*="captcha"],[class*="captcha"],iframe[src*="verify"]');
  const denied = /暂无权限访问|无权访问该页面|当前账号无访问权限/.test(body);
  const chooseAccount = /请选择.*(?:店铺|账户|广告账户)/.test(body);
  return {
    url: location.href,
    login,
    captcha,
    denied,
    choose_account: chooseAccount,
    ready: !login && !captcha && !denied && !chooseAccount,
  };
}"""

UNIQUE_INPUT_JS = r"""({ selector, value, pressEnter = false }) => {
  const vis = (e) => !!(e && e.getClientRects && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const hits = [...document.querySelectorAll(selector)].filter(vis);
  if (hits.length !== 1) return { ok: false, count: hits.length, reason: 'non_unique_target' };
  const el = hits[0];
  if (el.disabled || el.readOnly) return { ok: false, count: 1, reason: 'input_not_editable' };
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  if (setter) setter.call(el, String(value));
  else el.value = String(value);
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  if (pressEnter) {
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }));
    el.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }));
  }
  return { ok: el.value === String(value), count: 1, reason: '' };
}"""


class BatchAuditJournal:
    """仅用于展示与排错的批处理审计日志（原子落盘，最多保留最近 5 轮历史）。"""

    def __init__(self, path: Path, *, max_history: int = 5, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.max_history = max(1, int(max_history))
        self._clock = clock

    def load(self) -> Dict[str, Any]:
        if not self.path.is_file():
            return {"run_token": "", "last_run": None, "run_history": [], "item_attempts": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {"run_token": "", "last_run": None, "run_history": [], "item_attempts": {}}

    def begin(self, owner_id: str, item_ids: Sequence[str], scope: str = "default") -> str:
        state = self.load()
        token = uuid.uuid4().hex[:16]
        old = state.get("last_run")
        history: List[Any] = list(state.get("run_history") or [])
        if isinstance(old, dict) and old.get("run_id") and old.get("run_id") != token:
            history.append(old)
            if len(history) > self.max_history:
                history = history[-self.max_history :]
        state["run_token"] = token
        state["last_run"] = {
            "run_id": token,
            "owner_id": str(owner_id),
            "item_ids": [str(x) for x in item_ids],
            "scope": str(scope),
            "started_at": self._clock(),
            "finished_at": None,
        }
        state["run_history"] = history
        state.setdefault("item_attempts", {})
        atomic_write_json(self.path, state)
        return token

    def record_attempt(self, item_id: str, stage: str = "preparing") -> int:
        state = self.load()
        token = str(state.get("run_token") or "")
        if not token:
            raise RuntimeError("批处理 run_token 尚未建立")
        attempts = state.setdefault("item_attempts", {})
        prev = attempts.get(str(item_id)) or {}
        count = int(prev.get("attempt_count") or 0) + 1 if prev.get("run_id") == token else 1
        attempts[str(item_id)] = {
            "run_id": token,
            "item_id": str(item_id),
            "attempt_count": count,
            "stage": str(stage),
            "status": "running",
            "message": "",
            "updated_at": self._clock(),
        }
        atomic_write_json(self.path, state)
        return count

    def record_outcome(self, item_id: str, *, status: str, stage: str, message: str = "") -> None:
        state = self.load()
        attempts = state.setdefault("item_attempts", {})
        cur = attempts.get(str(item_id))
        if not isinstance(cur, dict):
            return
        cur["status"] = str(status)
        cur["stage"] = str(stage)
        cur["message"] = str(message)[:240]
        cur["updated_at"] = self._clock()
        atomic_write_json(self.path, state)

    def finish(self) -> None:
        state = self.load()
        if isinstance(state.get("last_run"), dict):
            state["last_run"]["finished_at"] = self._clock()
            atomic_write_json(self.path, state)
