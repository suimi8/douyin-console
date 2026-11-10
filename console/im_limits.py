"""Persistent IM send quotas: daily cap plus a sliding minute window.

The sender uses a three-step reservation protocol:

    reserve() -> commit()   # only after a confirmed server message id
    reserve() -> release()  # on validation/network/send failure

Reservations count toward both quotas while pending, so concurrent sends cannot
overshoot. Refused attempts record a `blocked` row and never consume quota; each
limit of 0 disables that dimension. ``check_and_consume`` is kept for backwards
compatibility, but new callers should use reserve/commit/release.

Every entry point accepts ``account_id`` (default ``""`` = legacy/default
account) and passes it straight to :class:`IMMessageStore`, so quotas are
isolated per account while sharing one store/file.
"""

from __future__ import annotations

import time
from typing import Dict, Optional, Tuple

try:
    from .im_store import IMMessageStore
except ImportError:  # direct/script execution fallback
    from im_store import IMMessageStore

_SHARED: Optional[IMMessageStore] = None


def _shared() -> IMMessageStore:
    """Idempotent store used by callers that do not supply their own."""
    global _SHARED
    if _SHARED is None:
        _SHARED = IMMessageStore()
    return _SHARED


def reserve(limit_per_day: int, limit_per_minute: int,
            conv_key: str = "", chars: int = 0,
            now: Optional[float] = None,
            store: Optional[IMMessageStore] = None,
            account_id: str = "",
            ) -> Tuple[bool, str, int, Dict[str, int]]:
    """Atomically check quotas and create a pending reservation.

    Returns (ok, reason, reservation_id, counts). On refusal reservation_id is
    0 and a blocked audit row has already been written.
    """
    if now is None:
        now = time.time()
    if store is None:
        store = _shared()
    ok, reason, rid, day_used, minute_used = store.reserve(
        now, limit_per_day, limit_per_minute, conv_key=conv_key, chars=chars,
        account_id=str(account_id or ""))
    return ok, reason, rid, {
        "day_used": day_used, "day_limit": limit_per_day,
        "minute_used": minute_used, "minute_limit": limit_per_minute,
    }


def commit(reservation_id: int,
           store: Optional[IMMessageStore] = None,
           account_id: str = "") -> None:
    """Mark a reservation as a confirmed sent message (counts as `ok`)."""
    if not reservation_id:
        return
    (store or _shared()).set_status(
        int(reservation_id), "ok", account_id=str(account_id or ""))


def release(reservation_id: int, reason: str = "",
            status: str = "error",
            store: Optional[IMMessageStore] = None,
            account_id: str = "") -> None:
    """Release a reservation; it immediately stops counting toward quotas."""
    if not reservation_id:
        return
    (store or _shared()).set_status(
        int(reservation_id), status, reason=reason,
        account_id=str(account_id or ""))


def current(now: Optional[float] = None,
            store: Optional[IMMessageStore] = None,
            account_id: str = "") -> Dict[str, int]:
    """Read current (day, minute) usage for one account without consuming."""
    if now is None:
        now = time.time()
    if store is None:
        store = _shared()
    day_used, minute_used = store.status_counts(
        now, account_id=str(account_id or ""))
    return {"day_used": day_used, "minute_used": minute_used}


def check_and_consume(limit_per_day: int, limit_per_minute: int,
                      conv_key: str = "", chars: int = 0,
                      now: Optional[float] = None,
                      store: Optional[IMMessageStore] = None,
                      account_id: str = "",
                      ) -> Tuple[bool, str, Dict[str, int]]:
    """Deprecated immediate-consume helper (kept for older callers/tests)."""
    ok, reason, rid, counts = reserve(
        limit_per_day, limit_per_minute, conv_key=conv_key, chars=chars,
        now=now, store=store, account_id=account_id)
    if ok:
        commit(rid, store=store, account_id=account_id)
    return ok, reason, counts
