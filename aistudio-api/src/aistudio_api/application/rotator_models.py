"""Daily usage and cooldown state for individual accounts and models."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .account_rotator import AccountRotator


LANE_LIMIT = 3
CARBON = "gemini-4-carbon"


class NoEligibleAccount(Exception):
    """No healthy account supports the model."""


class QuotaExhausted(Exception):
    """The request would exceed even the settled daily balance."""


@dataclass(slots=True)
class AttemptReservation:
    """One event-loop-owned lease. The original PT key never changes at midnight."""

    rotator: AccountRotator
    account_id: str
    norm_m: str
    pt_date: str
    w_plus: int
    launch_at: float
    interval: float
    released: bool = False

    @property
    def attempt_pt_date(self) -> str:
        return self.pt_date

    async def wait_for_launch(self) -> None:
        # A slow signer can miss its planned time. Space actual RPCs as well.
        stats = self.rotator._stats[self.account_id]
        while True:
            now = time.monotonic()
            delay = max(self.launch_at, stats.last_launch_ts + self.interval) - now
            if delay <= 0:
                stats.last_launch_ts = now
                return
            await asyncio.sleep(delay)

    def release(self) -> None:
        # Synchronous, like the lock body. No cancellation point between counters.
        if not self.released:
            self.released = True
            self.rotator._release_attempt(self)


@dataclass(eq=False, slots=True)
class _SlotWaiter:
    carbon: bool
    ready: bool = True
    event: asyncio.Event = field(default_factory=asyncio.Event)


class _GenerationQueue:
    """Pool-wide priority FIFO. Wakeups confer a recheck, never a lane."""

    def __init__(self) -> None:
        self.waiters: list[_SlotWaiter] = []

    def _first_ready(self) -> _SlotWaiter | None:
        return next((w for w in self.waiters if w.ready), None)

    def _wake_next(self) -> None:
        if waiter := self._first_ready():
            waiter.event.set()

    def notify(self) -> None:
        for waiter in self.waiters:
            waiter.ready = True
        self._wake_next()

    async def acquire(
        self, lock: asyncio.Lock, carbon: bool,
        try_reserve: Callable[[], AttemptReservation | None],
    ) -> AttemptReservation:
        waiter = _SlotWaiter(carbon)
        self.waiters.append(waiter)
        if carbon:
            self.waiters.sort(key=lambda w: not w.carbon)
        try:
            while True:
                async with lock:
                    waiter.event.clear()
                    if self._first_ready() is waiter:
                        if lease := try_reserve():
                            return lease
                        waiter.ready = False
                        self._wake_next()
                await waiter.event.wait()
        finally:
            self.waiters.remove(waiter)
            self._wake_next()


@dataclass(slots=True)
class AccountModelDailyStats:
    """单账号在特定模型当天的统计数据。"""

    requests: int = 0
    success: int = 0
    rate_limited: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    last_used: float = 0.0
    cooldown_until: float = 0.0
    drip_mode: bool = False
    partial_cancelled: int = 0
    cooldown_reason: str = ""
    cooldown_pt_date: str = ""
    model_locked_until: float = 0.0
    model_locked_strikes: int = 0
    model_locked_reason: str = ""

    @property
    def billable_used(self) -> int:
        return self.success + self.partial_cancelled

    def add_usage(self, usage: dict[str, object]) -> None:
        pt = int(str(usage.get("prompt_tokens") or 0))
        ct = int(str(usage.get("completion_tokens") or 0))
        tt = int(str(usage.get("total_tokens") or 0))
        details = usage.get("completion_tokens_details")
        rt = (
            int(str(details.get("reasoning_tokens") or 0))
            if isinstance(details, dict)
            else 0
        )
        cached = int(str(usage.get("cached_tokens") or 0))
        self.prompt_tokens += pt
        self.completion_tokens += ct
        self.reasoning_tokens += rt
        self.cached_tokens += cached
        self.total_tokens += max(tt, pt + ct)

    def clear_model_lock(self) -> None:
        self.model_locked_until = 0.0
        self.model_locked_strikes = 0
        self.model_locked_reason = ""

    def clear_cooldown(self) -> None:
        self.cooldown_until = 0.0
        self.cooldown_reason = ""
        self.cooldown_pt_date = ""
        self.drip_mode = False
        self.rate_limited = 0

    def to_dict(self) -> dict[str, object]:
        from . import account_rotator as _rot

        return _rot.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AccountModelDailyStats:
        def _as_int(v: object) -> int:
            try:
                return int(str(v)) if v is not None else 0
            except (ValueError, TypeError):
                return 0

        def _as_float(v: object) -> float:
            try:
                return float(str(v)) if v is not None else 0.0
            except (ValueError, TypeError):
                return 0.0

        return cls(
            requests=_as_int(data.get("requests")),
            success=_as_int(data.get("success")),
            rate_limited=_as_int(data.get("rate_limited")),
            errors=_as_int(data.get("errors")),
            prompt_tokens=_as_int(data.get("prompt_tokens")),
            completion_tokens=_as_int(data.get("completion_tokens")),
            reasoning_tokens=_as_int(data.get("reasoning_tokens")),
            cached_tokens=_as_int(data.get("cached_tokens")),
            total_tokens=_as_int(data.get("total_tokens")),
            last_used=_as_float(data.get("last_used")),
            cooldown_until=_as_float(data.get("cooldown_until")),
            drip_mode=bool(data.get("drip_mode")),
            partial_cancelled=_as_int(data.get("partial_cancelled")),
            cooldown_reason=str(data.get("cooldown_reason") or ""),
            cooldown_pt_date=str(data.get("cooldown_pt_date") or ""),
            model_locked_until=_as_float(data.get("model_locked_until")),
            model_locked_strikes=max(0, _as_int(data.get("model_locked_strikes"))),
            model_locked_reason=str(data.get("model_locked_reason") or "")[:200],
        )


@dataclass
class AccountStats:
    """账号多维透视与运行调度统计（按 Account x Model x Date 原生划分）。"""

    account_id: str
    # Process-local monotonic timestamps, excluded from to_dict().
    next_launch_ts: float = field(default=0.0, init=False)
    last_launch_ts: float = field(default=float("-inf"), init=False)
    total_requests: int = 0
    total_success: int = 0
    total_rate_limited: int = 0
    total_errors: int = 0
    auth_errors: int = 0
    last_used: float = 0.0
    last_rate_limited: float = 0.0
    last_auth_error: float = 0.0
    last_auth_verified_at: float = 0.0
    last_success_ts: float = 0.0
    session_expired: bool = False
    session_expired_reason: str = ""
    verification_required: bool = False
    verification_reason: str = ""
    verification_required_at: float = 0.0
    last_session_expired: float = 0.0
    # Only ServiceRestricted has a timed account-wide lock.
    restricted_until: float = 0.0
    restricted_reason: str = ""
    daily_date_la: str = ""
    daily_models: dict[str, AccountModelDailyStats] = field(default_factory=dict)

    @property
    def auth_unverified(self) -> bool:
        return self.auth_errors > 0 and self.last_auth_error >= self.last_auth_verified_at

    # 快捷属性，保持调用方代码简洁
    @property
    def requests(self) -> int:
        return self.total_requests

    @requests.setter
    def requests(self, val: int) -> None:
        self.total_requests = val

    @property
    def success(self) -> int:
        return self.total_success

    @success.setter
    def success(self, val: int) -> None:
        self.total_success = val

    @property
    def rate_limited(self) -> int:
        return self.total_rate_limited

    @rate_limited.setter
    def rate_limited(self, val: int) -> None:
        self.total_rate_limited = val

    @property
    def errors(self) -> int:
        return self.total_errors

    @errors.setter
    def errors(self, val: int) -> None:
        self.total_errors = val

    def _check_date_reset(self, current_la: str) -> None:
        """若跨入新的一天（美西 00:00 PST），自动清零今日模型统计。"""
        from . import account_rotator as _rot

        if not self.daily_date_la:
            self.daily_date_la = current_la
            return
        if self.daily_date_la < current_la:
            # An explicit upstream reset can extend beyond the local quota day.
            now = _rot.time.time()
            self.daily_models = {
                key: _rot.AccountModelDailyStats(
                    cooldown_until=row.cooldown_until,
                    cooldown_reason=row.cooldown_reason,
                    cooldown_pt_date=row.cooldown_pt_date,
                    drip_mode=True,
                )
                for key, row in self.daily_models.items()
                if row.drip_mode and row.cooldown_until > now
            }
            self.daily_date_la = current_la

    def get_model_daily(self, model: str | None) -> AccountModelDailyStats:
        """获取或创建指定模型在当天的统计对象。"""
        from . import account_rotator as _rot

        current_la = _rot.get_pacific_date_key()
        self._check_date_reset(current_la)
        norm_m = _rot.normalize_model_key(model) or "general"
        if norm_m not in self.daily_models:
            self.daily_models[norm_m] = _rot.AccountModelDailyStats()
        return self.daily_models[norm_m]

    def _quota_siblings(self, model: str | None) -> tuple[str, ...]:
        from . import account_rotator as _rot

        if not model:
            return ()
        norm_m = _rot.normalize_model_key(model)
        if not norm_m:
            return ()
        try:
            from aistudio_api.infrastructure.gateway.model_discovery import (
                model_discovery,
            )

            siblings = model_discovery.get_quota_family_siblings(norm_m)
            if siblings:
                return siblings
        except Exception:
            pass
        return (norm_m,)

    def _model_cooldown_until(self, model: str) -> float:
        """同组只共享日配额冷却，瞬时限流仅影响触发请求的模型。"""
        from . import account_rotator as _rot

        norm_m = _rot.normalize_model_key(model) or "general"
        row = self.daily_models.get(norm_m)
        until = max(row.cooldown_until, row.model_locked_until) if row else 0.0
        for key in self._quota_siblings(model):
            sibling = self.daily_models.get(key)
            if sibling and (
                sibling.cooldown_reason == "daily_quota"
                or (not sibling.cooldown_reason and sibling.drip_mode)
            ):
                until = max(until, sibling.cooldown_until)
        return until

    def is_available(self, model: str | None = None) -> bool:
        """检查账号在指定模型下是否可用（软限额超标不禁用，仅上游真 429 冷却与登录态失效不可用）。"""
        from . import account_rotator as _rot

        now = _rot.time.time()
        if self.session_expired or self.verification_required:
            return False
        if self.restricted_until > now:
            return False
        current_la = _rot.get_pacific_date_key(now)
        self._check_date_reset(current_la)

        return not model or self._model_cooldown_until(model) <= now

    def get_cooldown_remaining(self, model: str | None = None) -> float:
        """获取距离配额刷新的剩余秒数。"""
        from . import account_rotator as _rot

        now = _rot.time.time()
        self._check_date_reset(_rot.get_pacific_date_key(now))
        until = self._model_cooldown_until(model) if model else 0.0
        return max(0.0, max(self.restricted_until, until) - now)

    def record_success(
        self,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        *,
        attempt_pt_date: str | None = None,
        update_health: bool = True,
    ) -> None:
        from . import account_rotator as _rot

        now = _rot.time.time()
        if attempt_pt_date is not None and attempt_pt_date != _rot.get_pacific_date_key(now):
            return
        self.total_requests += 1
        self.total_success += 1
        self.last_used = now
        if update_health:
            self.last_success_ts = now
            self.last_auth_verified_at = max(self.last_auth_verified_at, now)
            self.auth_errors = 0

        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.success += 1
        m_stats.last_used = now
        if update_health and m_stats.cooldown_until <= now:
            m_stats.clear_cooldown()
        if usage:
            m_stats.add_usage(usage)

    def record_partial_usage(
        self,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        *,
        attempt_pt_date: str | None = None,
        had_error: bool = False,
    ) -> None:
        from . import account_rotator as _rot

        now = _rot.time.time()
        current_la = _rot.get_pacific_date_key(now)
        if attempt_pt_date is not None and attempt_pt_date != current_la:
            return
        self.total_requests += 1
        if had_error:
            self.total_errors += 1
        self.last_used = now
        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.partial_cancelled += 1
        if had_error:
            m_stats.errors += 1
        m_stats.last_used = now
        if usage:
            m_stats.add_usage(usage)

    def record_rate_limited(
        self,
        model: str | None = None,
        *,
        message: str | None = None,
        reset_seconds: int | None = None,
    ) -> None:
        from . import account_rotator as _rot

        now = _rot.time.time()
        self.total_requests += 1
        self.total_rate_limited += 1
        self.last_rate_limited = now

        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.rate_limited += 1
        m_stats.last_used = now
        current_la = _rot.get_pacific_date_key(now)
        text = message or ""
        deadline = None
        daily = False
        if not _rot._TRANSIENT_LIMIT.search(text):
            deadline = _rot.parse_resets_at(text)
            if deadline is None:
                seconds = (
                    reset_seconds
                    if reset_seconds is not None
                    else _rot.parse_quota_reset_seconds(text)
                )
                if seconds and seconds > 0:
                    deadline = now + seconds
            midnight = _rot.next_quota_reset_at(now).timestamp()
            daily = _rot.is_daily_quota_message(text) or (
                deadline is not None
                and deadline - now >= 1800
                and abs(deadline - midnight) <= 900
                and (
                    midnight - now >= 1800
                    or bool(_rot.re.search(r"midnight|pacific|daily|quota\s+reset", text, _rot.re.I))
                )
            )
            if daily and (deadline is None or deadline <= now):
                deadline = midnight

        if daily and deadline is not None:
            # 只给发起模型记一次 429，同组模型同步截止时间和原因。
            keys = {_rot.normalize_model_key(model) or "general", *self._quota_siblings(model)}
            rows = [self.get_model_daily(key) for key in keys]
            for row in rows:
                deadline = max(deadline, row.cooldown_until)
            for row in rows:
                row.cooldown_until = deadline
                row.cooldown_reason = "daily_quota"
                row.cooldown_pt_date = current_la
                row.drip_mode = True
            return

        # 已有日配额锁不应被并发返回的短期限流覆盖。
        if m_stats.cooldown_reason == "daily_quota" and m_stats.cooldown_until > now:
            return
        timed_reset = deadline is not None and deadline > now
        if deadline is None or deadline <= now:
            deadline = now + _rot.random.uniform(15, 25)
        if deadline >= m_stats.cooldown_until:
            m_stats.cooldown_until = deadline
            m_stats.cooldown_reason = "upstream_reset" if timed_reset else "transient_or_rpm"
            m_stats.cooldown_pt_date = ""
            m_stats.drip_mode = timed_reset

    def record_error(self, model: str | None = None) -> None:
        from . import account_rotator as _rot

        self.total_requests += 1
        self.total_errors += 1
        self.last_used = _rot.time.time()
        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.errors += 1
        m_stats.last_used = _rot.time.time()

    def record_restricted(
        self, model: str | None = None, *, reason: str = "", hours: float = 2.0
    ) -> None:
        """Apply a temporary account restriction for ServiceRestricted."""
        from . import account_rotator as _rot

        now = _rot.time.time()
        self.total_errors += 1
        self.auth_errors += 1
        self.last_auth_error = now
        self.restricted_until = now + max(600.0, hours * 3600)
        self.restricted_reason = (reason or "服务受限")[:200]
        _rot.logger.warning(
            "账号服务受限，冷却 %.1f 小时（不永久禁用）: %s",
            hours,
            self.restricted_reason,
        )

    def record_auth_error(self, model: str | None = None) -> None:
        from . import account_rotator as _rot

        now = _rot.time.time()
        self.total_requests += 1
        self.total_errors += 1
        self.auth_errors += 1
        self.last_auth_error = now
        self.last_used = now
        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.errors += 1

    def record_session_expired(self, model: str | None = None, *, reason: str = "") -> None:
        from . import account_rotator as _rot

        now = _rot.time.time()
        self.total_requests += 1
        self.total_errors += 1
        self.auth_errors += 1
        self.session_expired = True
        self.session_expired_reason = reason[:300]
        self.last_session_expired = now
        self.last_auth_error = now
        self.last_used = now
        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.errors += 1

    def clear_cooldown(self, model: str | None = None, *, clear_auth_flags: bool = False) -> None:
        from . import account_rotator as _rot

        if clear_auth_flags:
            self.auth_errors = 0
            self.session_expired = False
            self.session_expired_reason = ""
            self.last_session_expired = 0.0
            self.verification_required = False
            self.verification_reason = ""
            self.verification_required_at = 0.0
        if model:
            norm_m = _rot.normalize_model_key(model) or "general"
            if norm_m in self.daily_models:
                self.daily_models[norm_m].clear_model_lock()
            for key in {norm_m, *self._quota_siblings(model)}:
                if key in self.daily_models:
                    self.daily_models[key].clear_cooldown()
        else:
            self.restricted_until = 0.0
            self.restricted_reason = ""
            for st in self.daily_models.values():
                st.clear_cooldown()
                st.clear_model_lock()

    def to_dict(self) -> dict[str, object]:
        return {
            "account_id": self.account_id,
            "total_requests": self.total_requests,
            "total_success": self.total_success,
            "total_rate_limited": self.total_rate_limited,
            "total_errors": self.total_errors,
            "auth_errors": self.auth_errors,
            "last_used": self.last_used,
            "last_rate_limited": self.last_rate_limited,
            "last_auth_error": self.last_auth_error,
            "last_auth_verified_at": self.last_auth_verified_at,
            "last_success_ts": self.last_success_ts,
            "session_expired": self.session_expired,
            "session_expired_reason": self.session_expired_reason,
            "verification_required": self.verification_required,
            "verification_reason": self.verification_reason,
            "verification_required_at": self.verification_required_at,
            "restricted_until": self.restricted_until,
            "restricted_reason": self.restricted_reason,
            "last_session_expired": self.last_session_expired,
            "daily_date_la": self.daily_date_la,
            "daily_models": {
                m: m_stats.to_dict() for m, m_stats in self.daily_models.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AccountStats:
        from . import account_rotator as _rot

        def _as_int(v: object) -> int:
            try:
                return int(str(v)) if v is not None else 0
            except (ValueError, TypeError):
                return 0

        def _as_float(v: object) -> float:
            try:
                return float(str(v)) if v is not None else 0.0
            except (ValueError, TypeError):
                return 0.0

        raw_daily = data.get("daily_models")
        daily_models: dict[str, AccountModelDailyStats] = {}
        if isinstance(raw_daily, dict):
            for m, m_data in raw_daily.items():
                if isinstance(m_data, dict):
                    daily_models[str(m)] = _rot.AccountModelDailyStats.from_dict(m_data)

        # 兼容旧版本保存的扁平字段
        tot_req = _as_int(data.get("total_requests") or data.get("requests"))
        tot_succ = _as_int(data.get("total_success") or data.get("success"))
        tot_limit = _as_int(data.get("total_rate_limited") or data.get("rate_limited"))
        tot_err = _as_int(data.get("total_errors") or data.get("errors"))

        old_model_reqs = data.get("model_requests")
        old_model_cds = data.get("model_cooldowns")
        old_model_rates = data.get("model_rate_limited")
        old_model_drips = data.get("model_drip_mode")
        if not daily_models and (
            isinstance(old_model_reqs, dict)
            or isinstance(old_model_cds, dict)
            or isinstance(old_model_rates, dict)
            or isinstance(old_model_drips, dict)
        ):
            all_keys: set[str] = set()
            for source in (
                old_model_reqs,
                old_model_cds,
                old_model_rates,
                old_model_drips,
            ):
                if isinstance(source, dict):
                    all_keys.update(str(k) for k in source)
            for m_k in all_keys:
                daily_models[str(m_k)] = _rot.AccountModelDailyStats(
                    requests=_as_int(old_model_reqs.get(m_k))
                    if isinstance(old_model_reqs, dict)
                    else 0,
                    rate_limited=_as_int(old_model_rates.get(m_k))
                    if isinstance(old_model_rates, dict)
                    else 0,
                    cooldown_until=_as_float(old_model_cds.get(m_k))
                    if isinstance(old_model_cds, dict)
                    else 0.0,
                    drip_mode=bool(old_model_drips.get(m_k))
                    if isinstance(old_model_drips, dict)
                    else False,
                )
        return cls(
            account_id=str(data.get("account_id") or ""),
            total_requests=tot_req,
            total_success=tot_succ,
            total_rate_limited=tot_limit,
            total_errors=tot_err,
            auth_errors=_as_int(data.get("auth_errors")),
            last_used=_as_float(data.get("last_used")),
            last_rate_limited=_as_float(data.get("last_rate_limited")),
            last_auth_error=_as_float(data.get("last_auth_error")),
            last_auth_verified_at=_as_float(data.get("last_auth_verified_at")),
            last_success_ts=_as_float(data.get("last_success_ts")),
            session_expired=bool(data.get("session_expired")),
            session_expired_reason=str(data.get("session_expired_reason") or ""),
            verification_required=bool(data.get("verification_required")),
            verification_reason=str(data.get("verification_reason") or ""),
            verification_required_at=_as_float(data.get("verification_required_at")),
            restricted_until=_as_float(data.get("restricted_until")),
            restricted_reason=str(data.get("restricted_reason") or ""),
            last_session_expired=_as_float(data.get("last_session_expired")),
            daily_date_la=str(data.get("daily_date_la") or _rot.get_pacific_date_key()),
            daily_models=daily_models,
        )
