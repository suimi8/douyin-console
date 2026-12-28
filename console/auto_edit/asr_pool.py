# -*- coding: utf-8 -*-
"""常驻本地 Whisper 模型池与串行化推理队列（防冷启动重载与显存 OOM）。"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

_log = logging.getLogger("console.auto_edit.asr_pool")
T = TypeVar("T")
PoolKey = Tuple[str, str, str]


def _default_concurrency() -> int:
    raw = (os.environ.get("DY_ASR_CONCURRENCY") or "1").strip()
    try:
        return max(1, min(8, int(raw)))
    except ValueError:
        return 1


@dataclass
class _ModelEntry:
    key: PoolKey
    model: Any
    loaded_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    use_count: int = 0


class WhisperModelPool:
    """线程安全的常驻 WhisperModel 实例池 + 并发度受控推理队列。"""

    def __init__(
        self,
        *,
        concurrency: Optional[int] = None,
        model_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._entries: Dict[PoolKey, _ModelEntry] = {}
        self._hits: int = 0
        self._misses: int = 0
        self._active_jobs: int = 0
        self._queued_jobs: int = 0
        self._concurrency: int = max(1, int(concurrency if concurrency is not None else _default_concurrency()))
        self._sem = threading.Semaphore(self._concurrency)
        self._model_factory = model_factory

    def _build_model(
        self,
        model_size: str,
        device: str,
        compute_type: str,
        *,
        local_files_only: bool = True,
        loader: Optional[Callable[..., Any]] = None,
    ) -> Any:
        factory = loader or self._model_factory
        if factory is not None:
            return factory(model_size, device=device, compute_type=compute_type, local_files_only=local_files_only)
        from faster_whisper import WhisperModel  # type: ignore

        return WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            local_files_only=local_files_only,
        )

    def acquire_model(
        self,
        model_size: str,
        device: str = "cpu",
        compute_type: str = "int8",
        *,
        local_files_only: bool = True,
        loader: Optional[Callable[..., Any]] = None,
    ) -> Any:
        key: PoolKey = (str(model_size).strip() or "small", str(device).strip() or "cpu", str(compute_type).strip() or "int8")
        now = time.time()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                entry.last_used_at = now
                entry.use_count += 1
                self._hits += 1
                return entry.model
            self._misses += 1

        model = self._build_model(key[0], key[1], key[2], local_files_only=local_files_only, loader=loader)
        now2 = time.time()
        with self._lock:
            existing = self._entries.get(key)
            if existing is not None:
                existing.last_used_at = now2
                existing.use_count += 1
                return existing.model
            self._entries[key] = _ModelEntry(key=key, model=model, loaded_at=now2, last_used_at=now2, use_count=1)
            return model

    def invalidate_model(self, model_size: str, device: str, compute_type: str) -> bool:
        key: PoolKey = (str(model_size).strip() or "small", str(device).strip() or "cpu", str(compute_type).strip() or "int8")
        with self._lock:
            return self._entries.pop(key, None) is not None

    def run_serialized(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        with self._lock:
            self._queued_jobs += 1
        acquired = False
        try:
            self._sem.acquire()
            acquired = True
            with self._lock:
                self._queued_jobs = max(0, self._queued_jobs - 1)
                self._active_jobs += 1
            return fn(*args, **kwargs)
        finally:
            if acquired:
                with self._lock:
                    self._active_jobs = max(0, self._active_jobs - 1)
                self._sem.release()
            else:
                with self._lock:
                    self._queued_jobs = max(0, self._queued_jobs - 1)

    def evict_idle(self, max_idle_s: float = 1800.0) -> int:
        cutoff = time.time() - max(0.0, float(max_idle_s))
        evicted = 0
        with self._lock:
            stale = [k for k, e in self._entries.items() if e.last_used_at <= cutoff]
            for k in stale:
                self._entries.pop(k, None)
                evicted += 1
        return evicted

    def pool_stats(self) -> Dict[str, Any]:
        with self._lock:
            models_info: List[Dict[str, Any]] = [
                {
                    "model_size": e.key[0],
                    "device": e.key[1],
                    "compute_type": e.key[2],
                    "loaded_at": round(e.loaded_at, 3),
                    "last_used_at": round(e.last_used_at, 3),
                    "use_count": e.use_count,
                }
                for e in self._entries.values()
            ]
            return {
                "loaded_models": len(self._entries),
                "models": models_info,
                "hits": self._hits,
                "misses": self._misses,
                "active_jobs": self._active_jobs,
                "queued_jobs": self._queued_jobs,
                "concurrency": self._concurrency,
            }


_DEFAULT_POOL_LOCK = threading.Lock()
_DEFAULT_POOL: Optional[WhisperModelPool] = None


def get_asr_pool() -> WhisperModelPool:
    global _DEFAULT_POOL
    if _DEFAULT_POOL is None:
        with _DEFAULT_POOL_LOCK:
            if _DEFAULT_POOL is None:
                _DEFAULT_POOL = WhisperModelPool()
    return _DEFAULT_POOL


def acquire_model(
    model_size: str,
    device: str = "cpu",
    compute_type: str = "int8",
    *,
    local_files_only: bool = True,
    loader: Optional[Callable[..., Any]] = None,
) -> Any:
    return get_asr_pool().acquire_model(
        model_size, device=device, compute_type=compute_type, local_files_only=local_files_only, loader=loader
    )


def invalidate_model(model_size: str, device: str, compute_type: str) -> bool:
    return get_asr_pool().invalidate_model(model_size, device, compute_type)


def run_serialized(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return get_asr_pool().run_serialized(fn, *args, **kwargs)


def evict_idle(max_idle_s: float = 1800.0) -> int:
    return get_asr_pool().evict_idle(max_idle_s=max_idle_s)


def pool_stats() -> Dict[str, Any]:
    return get_asr_pool().pool_stats()
