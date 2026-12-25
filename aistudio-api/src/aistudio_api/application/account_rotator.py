"""Account rotation and sticky dispatch for multi-account management."""

from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aistudio_api.config import resolve_rotator_state_file, settings
from aistudio_api.infrastructure.account import account_store as _account_store_mod
from aistudio_api.infrastructure.utils.common import atomic_write_json

if TYPE_CHECKING:
    from aistudio_api.infrastructure.account.account_store import (
        AccountMeta,
        AccountStore,
    )
from aistudio_api.infrastructure.gateway.model_defaults import normalize_model_name
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("rotator")

PACIFIC = ZoneInfo("America/Los_Angeles")
_TRANSIENT_LIMIT = re.compile(
    r"per[ _-]?minute|rpm|tpm|model_capacity_exhausted|overloaded|high\s+demand",
    re.IGNORECASE,
)


def quota_reset_hour() -> int:
    return 0


def _quota_day_start(ts: float | None = None) -> datetime:
    now = datetime.fromtimestamp(time.time() if ts is None else ts, PACIFIC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def parse_resets_at(message: str | None) -> float | None:
    """Read absolute reset metadata even when embedded in an RPC diagnostic."""
    text = str(message or "").replace('\\"', '"')
    for raw in re.findall(r"""(?i)["']?\bresetsAt["']?\s*[:=]\s*["']?([\d.TZtz:+-]+)""", text):
        try:
            if re.fullmatch(r"\d+(?:\.\d+)?", raw):
                stamp = float(raw)
                datetime.fromtimestamp(stamp, UTC)
                return stamp
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp()
        except (ValueError, OverflowError, OSError):
            continue
    return None


def is_daily_quota_message(message: str | None) -> bool:
    return bool(re.search(r"daily|per[ _-]?day|(?<![a-z])rpd(?![a-z])|日配额|每日", message or "", re.I))


def parse_quota_reset_seconds(message: str | None) -> int | None:
    """从 Google 的 429 文案里抠出「配额多久后恢复」的秒数。

    真实文案（实测 2026-11-21）::

        You've reached your usage limit for this model
        (resets in 11 hours, 56 minutes).

    只有解析到明确时间才返回，否则 None。
    """
    if not message:
        return None
    deadline = parse_resets_at(message)
    if deadline is not None:
        return max(0, math.ceil(deadline - time.time()))
    text = str(message)
    # 只取 "resets in ..." 之后的那一小段，避免误伤其他数字
    match = re.search(r"resets?\s+in\s+([^)\n]{1,80})", text, re.IGNORECASE)
    if not match:
        return None
    segment = match.group(1).lower()

    total = 0
    found = False
    for value, unit in re.findall(
        r"(\d+(?:\.\d+)?)\s*(day|days|hour|hours|hr|hrs|minute|minutes|min|mins|second|seconds|sec|secs)",
        segment,
    ):
        amount = float(value)
        if unit.startswith("day"):
            total += amount * 86400
        elif unit.startswith(("hour", "hr")):
            total += amount * 3600
        elif unit.startswith(("minute", "min")):
            total += amount * 60
        else:
            total += amount
        found = True

    if not found:
        return None
    seconds = int(total)
    return seconds if seconds > 0 else None


def get_pacific_date_key(ts: float | None = None) -> str:
    return _quota_day_start(ts).date().isoformat()


def next_quota_reset_at(ts: float | None = None) -> datetime:
    return _quota_day_start(ts) + timedelta(days=1)


def get_seconds_until_pacific_midnight() -> float:
    now = time.time()
    return next_quota_reset_at(now).timestamp() - now


def normalize_model_key(model: str | None) -> str | None:
    """统一模型标识（剥离 models/、pg- 前缀及 -minimal/-low/-medium/-high/-xhigh 思考后缀并转小写）。"""
    if not model:
        return None
    from aistudio_api.application.gggateway_catalog import canonical_upstream_model

    norm = canonical_upstream_model(model)
    return norm or normalize_model_name(model)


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

    def clear_cooldown(self) -> None:
        self.cooldown_until = 0.0
        self.cooldown_reason = ""
        self.cooldown_pt_date = ""
        self.drip_mode = False
        self.rate_limited = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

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
        )


@dataclass
class AccountStats:
    """账号多维透视与运行调度统计（按 Account x Model x Date 原生划分）。"""

    account_id: str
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
        if not self.daily_date_la:
            self.daily_date_la = current_la
            return
        if self.daily_date_la < current_la:
            # An explicit upstream reset can extend beyond the local quota day.
            now = time.time()
            self.daily_models = {
                key: AccountModelDailyStats(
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
        current_la = get_pacific_date_key()
        self._check_date_reset(current_la)
        norm_m = normalize_model_key(model) or "general"
        if norm_m not in self.daily_models:
            self.daily_models[norm_m] = AccountModelDailyStats()
        return self.daily_models[norm_m]

    def _quota_siblings(self, model: str | None) -> tuple[str, ...]:
        if not model:
            return ()
        norm_m = normalize_model_key(model)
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
        norm_m = normalize_model_key(model) or "general"
        row = self.daily_models.get(norm_m)
        until = row.cooldown_until if row else 0.0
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
        now = time.time()
        if self.session_expired or self.verification_required:
            return False
        if self.restricted_until > now:
            return False
        current_la = get_pacific_date_key(now)
        self._check_date_reset(current_la)

        return not model or self._model_cooldown_until(model) <= now

    def get_cooldown_remaining(self, model: str | None = None) -> float:
        """获取距离配额刷新的剩余秒数。"""
        now = time.time()
        self._check_date_reset(get_pacific_date_key(now))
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
        now = time.time()
        if attempt_pt_date is not None and attempt_pt_date != get_pacific_date_key(now):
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
        now = time.time()
        current_la = get_pacific_date_key(now)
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
        now = time.time()
        self.total_requests += 1
        self.total_rate_limited += 1
        self.last_rate_limited = now

        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.rate_limited += 1
        m_stats.last_used = now
        current_la = get_pacific_date_key(now)
        text = message or ""
        deadline = None
        daily = False
        if not _TRANSIENT_LIMIT.search(text):
            deadline = parse_resets_at(text)
            if deadline is None:
                seconds = (
                    reset_seconds
                    if reset_seconds is not None
                    else parse_quota_reset_seconds(text)
                )
                if seconds and seconds > 0:
                    deadline = now + seconds
            midnight = next_quota_reset_at(now).timestamp()
            daily = is_daily_quota_message(text) or (
                deadline is not None
                and deadline - now >= 1800
                and abs(deadline - midnight) <= 900
                and (
                    midnight - now >= 1800
                    or bool(re.search(r"midnight|pacific|daily|quota\s+reset", text, re.I))
                )
            )
            if daily and (deadline is None or deadline <= now):
                deadline = midnight

        if daily and deadline is not None:
            # 只给发起模型记一次 429，同组模型同步截止时间和原因。
            keys = {normalize_model_key(model) or "general", *self._quota_siblings(model)}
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
            deadline = now + random.uniform(15, 25)
        if deadline >= m_stats.cooldown_until:
            m_stats.cooldown_until = deadline
            m_stats.cooldown_reason = "upstream_reset" if timed_reset else "transient_or_rpm"
            m_stats.cooldown_pt_date = ""
            m_stats.drip_mode = timed_reset

    def record_error(self, model: str | None = None) -> None:
        self.total_requests += 1
        self.total_errors += 1
        self.last_used = time.time()
        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.errors += 1
        m_stats.last_used = time.time()

    def record_restricted(
        self, model: str | None = None, *, reason: str = "", hours: float = 2.0
    ) -> None:
        """Apply a temporary account restriction for ServiceRestricted."""
        now = time.time()
        self.total_errors += 1
        self.auth_errors += 1
        self.last_auth_error = now
        self.restricted_until = now + max(600.0, hours * 3600)
        self.restricted_reason = (reason or "服务受限")[:200]
        logger.warning(
            "账号服务受限，冷却 %.1f 小时（不永久禁用）: %s",
            hours,
            self.restricted_reason,
        )

    def record_auth_error(self, model: str | None = None) -> None:
        now = time.time()
        self.total_requests += 1
        self.total_errors += 1
        self.auth_errors += 1
        self.last_auth_error = now
        self.last_used = now
        m_stats = self.get_model_daily(model)
        m_stats.requests += 1
        m_stats.errors += 1

    def record_session_expired(self, model: str | None = None, *, reason: str = "") -> None:
        now = time.time()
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
        if clear_auth_flags:
            self.auth_errors = 0
            self.session_expired = False
            self.session_expired_reason = ""
            self.last_session_expired = 0.0
            self.verification_required = False
            self.verification_reason = ""
            self.verification_required_at = 0.0
        if model:
            for key in self._quota_siblings(model):
                if key in self.daily_models:
                    self.daily_models[key].clear_cooldown()
        else:
            self.restricted_until = 0.0
            self.restricted_reason = ""
            for st in self.daily_models.values():
                st.clear_cooldown()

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
                    daily_models[str(m)] = AccountModelDailyStats.from_dict(m_data)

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
                daily_models[str(m_k)] = AccountModelDailyStats(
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
            daily_date_la=str(data.get("daily_date_la") or get_pacific_date_key()),
            daily_models=daily_models,
        )


class AccountRotator:
    """账号调度管理器。

    核心流程：
    1. 候选过滤（使能开关、登录态、分组、订阅要求、429 冷却）；
    2. 基于配额消耗比与订阅保护的打分择优；
    3. 业务分组与方案预设。
    """

    def __init__(self, account_store: AccountStore) -> None:
        self._store = account_store
        self.region_emergency_stop = False
        self.region_emergency_reason = ""
        self.region_emergency_at = 0.0
        self._stats: dict[str, AccountStats] = {}
        # 分模型号池指针：{模型名: 下次该使用的账号 id}
        # 每个模型各自独立，A 模型用了 1 号会指向 2 号，但 B 模型完全不受影响。
        self._model_cursor: dict[str, str] = {}
        # 每个模型最近一次 get_next_account 实际使用的池顺序（已按 tier/分组过滤）
        self._model_pool: dict[str, list[str]] = {}
        # 每个账号当前正在执行的并发上游生成流计数
        self._in_flight: dict[str, int] = {}
        # 只在内存中保留尝试开始时的美西日期、账号和模型对应的预占额度。
        self._model_inflight_reqs: dict[tuple[str, str, str], int] = {}
        self._model_inflight_toks: dict[tuple[str, str, str], int] = {}
        self._ultra_spill_epoch: dict[str, int] = {}
        self._ultra_spill_available_credit: dict[str, Fraction] = {}
        self._ultra_spill_leased: dict[str, dict[str, int]] = {}
        self._ultra_spill_active: dict[str, bool] = {}
        self._ultra_spill_owner: dict[str, str] = {}
        self._ultra_spill_pt_date = get_pacific_date_key()
        self._lock = asyncio.Lock()
        self._last_saved_time: float = 0.0
        self._save_task: asyncio.Task[None] | None = None
        self.load_state()
        self.cleanup_ghost_accounts()
        for account in self._store.list_accounts():
            if account.id not in self._stats:
                self._stats[account.id] = AccountStats(account_id=account.id)

    def load_state(self) -> None:
        """从持久化文件恢复账号统计状态。"""
        if not settings.persist_rotator:
            return
        state_file = resolve_rotator_state_file()
        if not state_file.is_file():
            return
        try:
            raw = state_file.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                for acc_id, item in data.items():
                    if acc_id == "__model_cursor__":
                        continue
                    if acc_id == "__region__" and isinstance(item, dict):
                        self.region_emergency_stop = bool(item.get("region_emergency_stop"))
                        self.region_emergency_reason = str(item.get("region_emergency_reason") or "")
                        self.region_emergency_at = float(item.get("region_emergency_at") or 0)
                        continue
                    if isinstance(item, dict):
                        self._stats[str(acc_id)] = AccountStats.from_dict(item)
                logger.info(
                    "加载账号统计: path=%s, 数量=%d",
                    state_file,
                    len(self._stats),
                )
        except Exception as e:
            logger.warning("读取账号统计失败 (%s): %s", state_file, e)

    def save_state(self) -> None:
        """持久化保存账号调度与统计状态。"""
        if not settings.persist_rotator or not _account_store_mod.is_primary_write_allowed():
            return
        state_file = resolve_rotator_state_file()
        try:
            payload: dict[str, object] = {
                acc_id: stats.to_dict() for acc_id, stats in self._stats.items()
            }
            if self.region_emergency_stop:
                payload["__region__"] = self.region_status()
            atomic_write_json(state_file, payload)
            self._last_saved_time = time.time()
        except Exception as e:
            logger.warning("保存账号统计失败 (%s): %s", state_file, e)

    def _schedule_debounced_save(self, delay: float = 2.0) -> None:
        if not settings.persist_rotator:
            return
        now = time.time()
        if now - self._last_saved_time >= 5.0:
            self.save_state()
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.save_state()
            return

        if self._save_task is not None and not self._save_task.done():
            return

        async def _delayed():
            await asyncio.sleep(delay)
            self.save_state()

        self._save_task = loop.create_task(_delayed())

    def increment_in_flight(self, account_id: str) -> None:
        if not account_id:
            return
        self._in_flight[account_id] = self._in_flight.get(account_id, 0) + 1

    def decrement_in_flight(self, account_id: str) -> None:
        if not account_id:
            return
        cur = self._in_flight.get(account_id, 0)
        if cur <= 1:
            self._in_flight.pop(account_id, None)
        else:
            self._in_flight[account_id] = cur - 1

    def get_in_flight(self, account_id: str) -> int:
        return self._in_flight.get(account_id, 0)

    def acquire_model_inflight(
        self,
        account_id: str,
        model: str,
        *,
        attempt_pt_date: str,
        est_tokens: int = 0,
    ) -> None:
        norm_m = normalize_model_key(model) or "general"
        key = (attempt_pt_date, account_id, norm_m)
        self._model_inflight_reqs[key] = self._model_inflight_reqs.get(key, 0) + 1
        if est_tokens > 0:
            self._model_inflight_toks[key] = (
                self._model_inflight_toks.get(key, 0) + est_tokens
            )

    def release_model_inflight(
        self,
        account_id: str,
        model: str,
        *,
        attempt_pt_date: str,
        est_tokens: int = 0,
    ) -> None:
        norm_m = normalize_model_key(model) or "general"
        key = (attempt_pt_date, account_id, norm_m)
        if key in self._model_inflight_reqs:
            self._model_inflight_reqs[key] = max(0, self._model_inflight_reqs[key] - 1)
            if self._model_inflight_reqs[key] == 0:
                self._model_inflight_reqs.pop(key, None)
        if est_tokens > 0 and key in self._model_inflight_toks:
            self._model_inflight_toks[key] = max(
                0, self._model_inflight_toks[key] - est_tokens
            )
            if self._model_inflight_toks[key] == 0:
                self._model_inflight_toks.pop(key, None)

    def evaluate_account_model_bucket(
        self, account_id: str, model: str, tier: str
    ) -> dict[str, int | bool]:
        """按美西当日的次数和 token 双重限制，分别计算结算和预占后的余量。"""
        from aistudio_api.infrastructure.gateway.model_defaults import (
            resolve_tier_quota_limits,
        )

        norm_m = normalize_model_key(model) or "general"
        current_la = get_pacific_date_key()
        key = (current_la, account_id, norm_m)
        inflight_reqs = self._model_inflight_reqs.get(key, 0)
        inflight_toks = self._model_inflight_toks.get(key, 0)
        limits = resolve_tier_quota_limits(tier, norm_m)
        daily_lim = limits.daily_limit
        tok_lim = limits.daily_token_limit or 0
        bm = max(1, tok_lim // daily_lim) if daily_lim > 0 and tok_lim > 0 else 0

        st = self.get_account_stats(account_id)
        if st is not None:
            st._check_date_reset(current_la)
        row = st.daily_models.get(norm_m) if st else None
        billable_used = row.billable_used if row else 0
        tok_used = row.total_tokens if row else 0
        available = (
            st is not None
            and self.is_account_available(account_id, norm_m)
            and not (st.auth_errors and st.last_auth_error >= st.last_auth_verified_at)
        )
        settled_effective_remaining = 0
        effective_remaining = 0
        if (available and daily_lim > billable_used
                and (tok_lim <= 0 or tok_used < tok_lim)):
            settled_effective_remaining = max(0, daily_lim - billable_used)
            effective_remaining = max(0, daily_lim - billable_used - inflight_reqs)
            if tok_lim > 0:
                settled_effective_remaining = min(
                    settled_effective_remaining, max(0, (tok_lim - tok_used) // bm)
                )
                effective_remaining = min(
                    effective_remaining, max(0, (tok_lim - tok_used - inflight_toks) // bm)
                )
        return {
            "available": available,
            "daily_limit": daily_lim,
            "token_limit": tok_lim,
            "billable_used": billable_used,
            "tokens_used": tok_used,
            "inflight_reqs": inflight_reqs,
            "inflight_toks": inflight_toks,
            "benchmark_tokens": bm,
            "settled_effective_remaining": settled_effective_remaining,
            "effective_remaining": effective_remaining,
        }

    def has_ultra_carbon_pressure(self, ultra_id: str | None = None) -> bool:
        """检查指定或全部 Ultra 账号上正在生成或等待名额的 4C 请求。"""
        from aistudio_api.application.account_orchestrator import (
            _queues,
            is_ultra_account,
        )

        return any(
            (ultra_id is None or account.id == ultra_id)
            and is_ultra_account(tier=account.tier)
            and (queue := _queues.get(account.id)) is not None
            and (queue.active_carbon > 0 or queue.waiting_carbon > 0)
            for account in self._store.list_accounts()
        )

    def reset_ultra_spill_epoch(self, norm_m: str) -> None:
        self._ultra_spill_epoch[norm_m] = self._ultra_spill_epoch.get(norm_m, 1) + 1
        self._ultra_spill_available_credit[norm_m] = Fraction(0)
        for lease in self._ultra_spill_leased.pop(norm_m, {}):
            self._ultra_spill_owner.pop(lease, None)
        self._ultra_spill_active[norm_m] = False

    def invalidate_ultra_spills(self) -> None:
        for norm_m in self._ultra_spill_epoch:
            self.reset_ultra_spill_epoch(norm_m)

    def _check_ultra_spill_day(self) -> None:
        current_la = get_pacific_date_key()
        if self._ultra_spill_pt_date != current_la:
            self.invalidate_ultra_spills()
            self._ultra_spill_pt_date = current_la

    def issue_pending_ultra_spill_lease(self, model: str, account_id: str) -> str:
        self._check_ultra_spill_day()
        norm_m = normalize_model_key(model) or "general"
        cur_epoch = self._ultra_spill_epoch.setdefault(norm_m, 1)
        lease_id = f"spill-{uuid.uuid4().hex[:16]}"
        self._ultra_spill_leased.setdefault(norm_m, {})[lease_id] = cur_epoch
        self._ultra_spill_owner[lease_id] = account_id
        logger.debug("签发 Ultra 溢出凭证: model=%s account=%s epoch=%d", norm_m, account_id, cur_epoch)
        return lease_id

    def is_ultra_spill_lease_valid(self, spill_lease_id: str) -> bool:
        self._check_ultra_spill_day()
        for norm_m, leases in self._ultra_spill_leased.items():
            if spill_lease_id in leases:
                return (
                    leases[spill_lease_id] == self._ultra_spill_epoch.get(norm_m, 1)
                    and self._ultra_spill_active.get(norm_m, False) is True
                )
        return False

    def confirm_ultra_spill(self, spill_lease_id: str) -> None:
        self._check_ultra_spill_day()
        self._ultra_spill_owner.pop(spill_lease_id, None)
        for leases in self._ultra_spill_leased.values():
            if leases.pop(spill_lease_id, None) is not None:
                return

    def cancel_ultra_spill(self, spill_lease_id: str) -> None:
        self._check_ultra_spill_day()
        self._ultra_spill_owner.pop(spill_lease_id, None)
        for norm_m, leases in self._ultra_spill_leased.items():
            issue_epoch = leases.pop(spill_lease_id, None)
            if issue_epoch is None:
                continue
            if issue_epoch == self._ultra_spill_epoch.get(norm_m, 1):
                self._ultra_spill_available_credit[norm_m] = (
                    self._ultra_spill_available_credit.get(norm_m, Fraction(0)) + Fraction(1)
                )
            return

    def get_account_stats(self, account_id: str) -> AccountStats | None:
        """获取指定账号的统计对象。"""
        stats = self._stats.get(account_id)
        if stats is None and any(
            a.id == account_id for a in self._store.list_accounts()
        ):
            stats = AccountStats(account_id=account_id)
            self._stats[account_id] = stats
        return stats

    def is_account_available(self, account_id: str, model: str | None = None) -> bool:
        """检查指定账号在特定模型下是否可用（遵循使能开关、ACL、登录态与真 429 冷却）。"""
        account = self._store.get_account(account_id)
        if self.region_emergency_stop or not account or not account.enabled:
            return False
        if model and not self._tier_allowed(model, account.tier):
            return False
        stats = self.get_account_stats(account_id)
        if not (stats and stats.is_available(model)):
            return False

        if model:
            try:
                from aistudio_api.application import account_acl

                base = normalize_model_key(model) or ""
                if base and account_acl.load() and not account_acl.is_allowed(account_id, base):
                    # 仅当至少存在一个同样可用的账号被 ACL 放行时才拒绝；全池被阻断时保持回退一致
                    for other in self._store.list_accounts():
                        if not other.enabled or other.id == account_id:
                            continue
                        other_stats = self.get_account_stats(other.id)
                        if (
                            other_stats
                            and other_stats.is_available(model)
                            and account_acl.is_allowed(other.id, base)
                        ):
                            return False
            except Exception:  # noqa: BLE001
                pass
        return True

    @staticmethod
    def _tier_allowed(model: str, tier: str) -> bool:
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        return model_discovery.is_model_allowed_for_tier(model, tier)

    def region_status(self) -> dict[str, object]:
        return {
            "region_emergency_stop": self.region_emergency_stop,
            "region_emergency_reason": self.region_emergency_reason,
            "region_emergency_at": self.region_emergency_at,
        }

    def trigger_region_emergency_stop(self, reason: str) -> None:
        if not self.region_emergency_stop:
            self.region_emergency_stop = True
            self.region_emergency_reason = reason[:300]
            self.region_emergency_at = time.time()
            logger.error("Region emergency stop: %s", self.region_emergency_reason)
            self.save_state()

    def _reset_region(self) -> None:
        self.region_emergency_stop = False
        self.region_emergency_reason = ""
        self.region_emergency_at = 0.0

    def record_verification_required(self, account_id: str, reason: str = "") -> None:
        stats = self._stats.setdefault(account_id, AccountStats(account_id))
        stats.verification_required = True
        stats.verification_reason = reason[:300]
        stats.verification_required_at = time.time()
        self.save_state()

    def get_all_stats(self) -> dict[str, object]:
        # Keep the historical direct account-id lookup.
        return {**self.get_account_rows(), **self.region_status()}

    def get_rotation_snapshot(self) -> dict[str, object]:
        return {"accounts": self.get_account_rows(), **self.region_status()}

    def get_account_rows(self) -> dict[str, dict[str, object]]:
        """获取所有账号的运行透视与配额状态。"""
        from aistudio_api.infrastructure.gateway.model_defaults import (
            resolve_tier_quota_limits,
        )

        result: dict[str, dict[str, object]] = {}
        current_la = get_pacific_date_key()

        for account in self._store.list_accounts():
            stats = self._stats.get(account.id, AccountStats(account_id=account.id))
            stats._check_date_reset(current_la)
            tier_str = getattr(account, "tier", "Free") or "Free"

            today_models_data: dict[str, dict[str, object]] = {}
            model_cooldowns_dict: dict[str, dict[str, object]] = {}
            now = time.time()
            remaining = max(0.0, stats.restricted_until - now)
            today_total_requests = 0
            today_total_tokens = 0

            for m_key, m_stats in stats.daily_models.items():
                today_total_requests += m_stats.requests
                today_total_tokens += m_stats.total_tokens
                limits = resolve_tier_quota_limits(tier_str, m_key)
                quota = limits.daily_limit
                token_quota = limits.daily_token_limit
                req_pct = round((m_stats.requests / max(1, quota)) * 100, 1)
                tok_pct = (
                    round((m_stats.total_tokens / token_quota) * 100, 1)
                    if token_quota and token_quota > 0
                    else 0.0
                )
                used_pct = max(req_pct, tok_pct)
                rem_cd = max(0, math.ceil(m_stats.cooldown_until - now))
                if rem_cd:
                    remaining = max(remaining, rem_cd)
                    model_cooldowns_dict[m_key] = {
                        "cooldown_remaining": rem_cd,
                        "cooldown_until": m_stats.cooldown_until,
                        "resets_at": datetime.fromtimestamp(m_stats.cooldown_until, UTC).isoformat(),
                        "drip_mode": m_stats.drip_mode,
                    }

                today_models_data[m_key] = {
                    "requests": m_stats.requests,
                    "success": m_stats.success,
                    "rate_limited": m_stats.rate_limited,
                    "errors": m_stats.errors,
                    "prompt_tokens": m_stats.prompt_tokens,
                    "completion_tokens": m_stats.completion_tokens,
                    "reasoning_tokens": m_stats.reasoning_tokens,
                    "cached_tokens": m_stats.cached_tokens,
                    "total_tokens": m_stats.total_tokens,
                    "configured_quota": quota,
                    "configured_token_quota": token_quota,
                    "quota_used_percent": used_pct,
                    "token_quota_used_percent": tok_pct,
                    "cooldown_remaining": rem_cd,
                    "drip_mode": m_stats.drip_mode,
                    "is_available": account.enabled and not self.region_emergency_stop
                    and stats.is_available(m_key) and self._tier_allowed(m_key, tier_str),
                }
            health = "healthy"
            if not account.enabled:
                health = "disabled"
            elif self.region_emergency_stop:
                health = "region_blocked"
            elif stats.verification_required:
                health = "verification_required"
            elif stats.session_expired:
                health = "session_expired"
            elif stats.restricted_until > now:
                health = "restricted"
            elif model_cooldowns_dict:
                health = "cooldown"
            result[account.id] = {
                "health_state": health,
                "verification_required": stats.verification_required,
                "verification_reason": stats.verification_reason,
                "verification_required_at": stats.verification_required_at,
                "in_flight": self.get_in_flight(account.id),
                "name": account.name,
                "email": account.email,
                "auth_user": account.auth_user,
                "tier": tier_str,
                "enabled": account.enabled,
                "group": account.group,
                "notes": account.notes,
                "restricted_remaining": max(0, int(stats.restricted_until - time.time()))
                if stats.restricted_until > time.time()
                else 0,
                "restricted_reason": stats.restricted_reason,
                "requests": stats.total_requests,
                "success": stats.total_success,
                "rate_limited": stats.total_rate_limited,
                "errors": stats.total_errors,
                "today_total_requests": today_total_requests,
                "today_total_tokens": today_total_tokens,
                "last_used": (
                    datetime.fromtimestamp(stats.last_used, tz=UTC).isoformat()
                    if stats.last_used
                    else None
                ),
                "last_rate_limited": (
                    datetime.fromtimestamp(stats.last_rate_limited, tz=UTC).isoformat()
                    if stats.last_rate_limited
                    else None
                ),
                "is_available": account.enabled and not self.region_emergency_stop and stats.is_available(),
                "session_expired": stats.session_expired,
                "session_expired_reason": stats.session_expired_reason,
                "last_auth_verified_at": stats.last_auth_verified_at,
                "last_success_ts": stats.last_success_ts,
                "auth_errors": stats.auth_errors,
                "cooldown_remaining": math.ceil(remaining),
                "model_cooldowns": model_cooldowns_dict,
                "today_models": today_models_data,
                # 保持前端现有组件向下读取容错
                "model_requests": {
                    m: s.requests for m, s in stats.daily_models.items()
                },
                "model_rate_limited": {
                    m: s.rate_limited for m, s in stats.daily_models.items()
                },
                "model_drip_mode": {
                    m: s.drip_mode for m, s in stats.daily_models.items()
                },
            }
        return result

    def _get_eligible_candidates(
        self,
        model: str | None = None,
        required_tiers: tuple[str, ...] | list[str] | None = None,
        active_groups: tuple[str, ...] | list[str] | None = None,
    ) -> list[tuple[AccountMeta, AccountStats]]:
        """过滤可用账号候选（使能开关、登录态、分组、订阅准入、429 冷却）。"""
        if self.region_emergency_stop:
            return []
        accounts = self._store.list_accounts()
        candidates: list[tuple[AccountMeta, AccountStats]] = []

        from aistudio_api.infrastructure.account.cookie_parser import (
            normalize_benefit_tier,
        )

        allowed_tier_keys = (
            {normalize_benefit_tier(t).lower() for t in required_tiers}
            if required_tiers
            else set()
        )
        for account in accounts:
            # 1. 主开关门禁
            if not account.enabled or (model and not self._tier_allowed(model, account.tier)):
                continue
            # 2. 业务分组过滤
            if active_groups and account.group not in active_groups:
                continue
            # 3. 目标模型显式要求订阅过滤 (如 Pro/Ultra 抢切)
            if (
                allowed_tier_keys
                and normalize_benefit_tier(account.tier).lower()
                not in allowed_tier_keys
            ):
                continue
            stats = self._stats.setdefault(
                account.id, AccountStats(account_id=account.id)
            )
            # 4. 登录态与真 429 冷却检查
            if not stats.is_available(model):
                continue

            candidates.append((account, stats))

        # 5. 账号 × 模型 ACL：**过滤后为空就回退**，避免用户误配置把整池清空
        if model and candidates:
            try:
                from aistudio_api.application import account_acl

                _base = normalize_model_key(model) or ""
                if _base:
                    acl_cfg = account_acl.load()
                    if acl_cfg:
                        allowed = [
                            (acc, st)
                            for acc, st in candidates
                            if account_acl.is_allowed(acc.id, _base)
                        ]
                        if allowed:
                            candidates = allowed
                        elif acl_cfg:
                            logger.warning(
                                "账号模型 ACL 过滤后无可用候选，本次忽略 ACL: model=%s",
                                _base,
                            )
            except Exception:  # noqa: BLE001
                pass

        return candidates

    def _score_candidate(
        self,
        account: AccountMeta,
        stats: AccountStats,
        model: str | None,
        current_account_id: str | None,
    ) -> float:
        """评估候选账号权重，综合考虑配额使用率、订阅层级、错误历史与空闲时间，选择成本最低的可用账号。"""
        from aistudio_api.infrastructure.gateway.model_defaults import (
            resolve_tier_quota_limits,
        )

        limits = resolve_tier_quota_limits(account.tier, model)
        m_stats = stats.get_model_daily(model)
        req_today = m_stats.requests

        # 1. 配额消耗比 (请求次数与 Token 数取最大消耗比，超额不禁用，仅增加成本分)
        req_exhaustion = req_today / max(1, limits.daily_limit)
        tok_exhaustion = (
            (m_stats.total_tokens / limits.daily_token_limit)
            if limits.daily_token_limit and limits.daily_token_limit > 0
            else 0.0
        )
        exhaustion_rate = max(req_exhaustion, tok_exhaustion)
        # 2. 调度配置与加权读取 (严格由 config.yaml 驱动，禁止硬编码与 fallback)
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
        )

        rot_cfg = get_configured_rotator_settings()
        raw_weights = rot_cfg["tier_weights"]
        if not isinstance(raw_weights, dict):
            raise RuntimeError("rotator 配置缺少 tier_weights 配置块")
        tier_clean = (account.tier or "Free").strip()
        matched_weight = None
        for k, v in raw_weights.items():
            if str(k).lower() == tier_clean.lower():
                matched_weight = float(str(v))
                break
        if matched_weight is None:
            matched_weight = float(str(raw_weights.get("Free", 0.0)))
        tier_weight = matched_weight

        strategy = str(rot_cfg.get("strategy") or "sticky").strip().lower()
        bonus_val = float(str(rot_cfg["stickiness_bonus"]))
        stick_threshold = float(str(rot_cfg["stickiness_threshold"]))
        drip_val = float(str(rot_cfg["drip_penalty"]))

        # 3. 黏性奖励：若启用 sticky 策略且当前账号为活跃账号且未超设定配额阈值，给予减分奖励
        stickiness_bonus = (
            -bonus_val
            if (
                strategy == "sticky"
                and account.id == current_account_id
                and exhaustion_rate < stick_threshold
            )
            else 0.0
        )
        drip_penalty = drip_val if m_stats.drip_mode else 0.0

        # 5. 错误与空闲时间
        now = time.time()
        idle_minutes = max(0.0, (now - stats.last_used) / 60.0)

        # 综合成本分：得分越低越优先选派
        return (
            (exhaustion_rate * 1000.0)
            + (tier_weight * 150.0)
            + (req_today * 5.0)
            + (stats.auth_errors * 200.0)
            + (stats.total_errors * 20.0)
            + drip_penalty
            + stickiness_bonus
            - min(100.0, idle_minutes * 0.5)
        )

    def _ultra_spill_pool_usage(
        self, norm_m: str, accounts: list[AccountMeta]
    ) -> tuple[Fraction, list[AccountMeta]]:
        """按各账号日限额加权计算双木桶消耗率，空池视作已耗尽。"""
        capacity = remaining = 0
        available = []
        for account in accounts:
            bucket = self.evaluate_account_model_bucket(account.id, norm_m, account.tier)
            capacity += max(0, bucket["daily_limit"])
            remaining += bucket["effective_remaining"]
            if bucket["effective_remaining"] > 0:
                available.append(account)
        used = Fraction(capacity - remaining, capacity) if capacity else Fraction(1)
        return used, available

    def _select_ultra_spill(
        self, norm_m: str, non_ultra: list[AccountMeta], ultra: list[AccountMeta]
    ) -> AccountMeta | None:
        """在选号锁内更新迟滞状态、累计精确信用并签发一次性凭证。"""
        from aistudio_api.application.account_orchestrator import (
            _queues,
            account_concurrency_limit,
        )
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_pool_capacity_settings,
        )

        self._ultra_spill_epoch.setdefault(norm_m, 1)
        if self.has_ultra_carbon_pressure():
            self.reset_ultra_spill_epoch(norm_m)
            return None

        pro_used, non_ultra_available = self._ultra_spill_pool_usage(norm_m, non_ultra)
        ultra_used, ultra_available = self._ultra_spill_pool_usage(norm_m, ultra)
        lead = pro_used - ultra_used
        limits = get_pool_capacity_settings()
        watermark = Fraction(str(limits["ultra_spill_pro_watermark"]))
        enter = Fraction(str(limits["ultra_spill_lead_enter"]))
        exit_lead = Fraction(str(limits["ultra_spill_lead_exit"]))
        if lead <= exit_lead:
            if self._ultra_spill_active.get(norm_m):
                self.reset_ultra_spill_epoch(norm_m)
        elif pro_used >= watermark and lead >= enter:
            self._ultra_spill_active[norm_m] = True

        def free_slots(account: AccountMeta) -> int:
            queue = _queues.get(account.id)
            active = max(self.get_in_flight(account.id), queue.active if queue else 0)
            pending = sum(owner == account.id for owner in self._ultra_spill_owner.values())
            return account_concurrency_limit(account_id=account.id, tier=account.tier) - active - pending

        headroom = [acc for acc in non_ultra_available if free_slots(acc) > 0]
        if not ultra_available:
            return None
        if not headroom:
            # Busy overflow or exhausted Pro daily quota uses no watermark credit.
            return next((acc for acc in ultra_available if free_slots(acc) > 0), None)
        if not self._ultra_spill_active.get(norm_m):
            return None

        credit = self._ultra_spill_available_credit.get(norm_m, Fraction(0))
        credit += Fraction(1, len(headroom) + 1)
        self._ultra_spill_available_credit[norm_m] = credit
        if credit < 1:
            return None

        for account in sorted(ultra_available, key=lambda acc: self.get_in_flight(acc.id)):
            if free_slots(account) <= 0:
                continue
            self._ultra_spill_available_credit[norm_m] -= Fraction(1)
            lease_id = self.issue_pending_ultra_spill_lease(norm_m, account.id)
            # 凭证只随本次派号结果返回，不能写入共享账号或持久化注册表。
            selected = replace(account)
            vars(selected)["spill_lease_id"] = lease_id
            return selected
        return None

    async def get_next_account(
        self,
        model: str | None = None,
        current_account_id: str | None = None,
        failed_account_id: str | None = None,
        required_tiers: tuple[str, ...] | list[str] | None = None,
        active_groups: tuple[str, ...] | list[str] | None = None,
        *,
        is_session_expired: bool = False,
        allow_ultra_spill: bool = False,
        excluded_ids: set[str] | None = None,
    ) -> AccountMeta | None:
        """通过硬性过滤与软配额打分挑选最佳就绪账号。"""
        from aistudio_api.application.account_orchestrator import (
            account_concurrency_limit,
            is_ultra_account,
        )
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
            resolve_tier_quota_limits,
        )

        async with self._lock:
            self._check_ultra_spill_day()
            candidates = self._get_eligible_candidates(
                model=model,
                required_tiers=required_tiers,
                active_groups=active_groups,
            )
            norm_m = normalize_model_key(model) or "general"
            if excluded_ids:
                candidates = [(a, s) for a, s in candidates if a.id not in excluded_ids]
            is_carbon = "carbon" in norm_m.lower()
            cfg = get_configured_rotator_settings()
            protect_ultra = bool(cfg.get("protect_ultra_tier", True))
            ultra: list[AccountMeta] = []
            if not is_carbon and protect_ultra:
                # 在任何单账号回退及常规调度前隔离 Ultra，只有凭证路径能选中它。
                ordinary = []
                for account, stats in candidates:
                    if is_ultra_account(tier=account.tier):
                        if account.id != failed_account_id:
                            ultra.append(account)
                    else:
                        ordinary.append((account, stats))
                candidates = ordinary

            valid_candidates = [
                (a, s) for a, s in candidates if a.id != failed_account_id
            ]
            if allow_ultra_spill and not is_carbon:
                selected = self._select_ultra_spill(
                    norm_m, [a for a, _ in valid_candidates], ultra
                )
                if selected is not None:
                    return selected
            if not valid_candidates:
                if is_session_expired or not candidates:
                    return None
                return candidates[0][0]

            strategy = str(cfg.get("strategy") or "per_model_round_robin").strip().lower()
            if not is_carbon and model and cfg.get("protect_ultra_tier", True):
                headroom = [
                    (acc, st)
                    for acc, st in valid_candidates
                    if self.get_in_flight(acc.id) < account_concurrency_limit(
                        account_id=acc.id, tier=acc.tier
                    )
                    and self.evaluate_account_model_bucket(
                        acc.id, norm_m, acc.tier
                    )["effective_remaining"] > 0
                ]
                if headroom:
                    valid_candidates = headroom

            # 分模型严格轮换：每个模型维护一个独立指针，指向「本次该用哪个号」。
            if strategy in {"quota_balanced", "balanced"}:

                def _balanced_key(item: tuple[AccountMeta, AccountStats]) -> tuple[float, int, float, int, str]:
                    acc, st = item
                    m_st = st.get_model_daily(model)
                    lim = resolve_tier_quota_limits(acc.tier, model)
                    req_ratio = m_st.billable_used / max(1, lim.daily_limit)
                    tok_ratio = (
                        (m_st.total_tokens / lim.daily_token_limit)
                        if lim.daily_token_limit and lim.daily_token_limit > 0
                        else 0.0
                    )
                    used_ratio = max(req_ratio, tok_ratio)
                    in_flight = self._in_flight.get(acc.id, 0)
                    penalty = (
                        (0.50 if m_st.drip_mode else 0.0)
                        + (st.auth_errors * 0.20)
                        + (m_st.errors * 0.05)
                        + (in_flight * 0.12)
                    )
                    return (
                        round(used_ratio + penalty, 6),
                        in_flight,
                        float(m_st.last_used),
                        int(m_st.requests),
                        acc.id,
                    )

                best_account, _ = min(valid_candidates, key=_balanced_key)
                if current_account_id and best_account.id != current_account_id:
                    logger.info(
                        "按模型额度比例均衡调度: %s -> %s (tier=%s), model=%s",
                        current_account_id,
                        best_account.id,
                        best_account.tier,
                        model,
                    )
                return best_account

            if strategy in {"least_used", "least_used_per_model"}:
                def _least_used_key(item: tuple[AccountMeta, AccountStats]) -> tuple[int, int, float, str]:
                    acc, st = item
                    m_st = st.get_model_daily(model)
                    return (
                        1 if m_st.drip_mode else 0,
                        int(m_st.requests),
                        float(m_st.last_used),
                        acc.id,
                    )

                best_account, _ = min(valid_candidates, key=_least_used_key)
                return best_account

            if strategy in {
                "round_robin",
                "round-robin",
                "rr",
                "per_model_round_robin",
            }:
                key = normalize_model_key(model) or "general"
                by_id = {a.id: a for a, _ in valid_candidates}
                # 池顺序按账号 id 稳定排序，避免每次顺序漂移
                pool = sorted(by_id)
                # 记录本次实际使用的池，advance 时按同一顺序推进，避免和全量池错位
                self._model_pool[key] = pool
                cursor = self._model_cursor.get(key)

                # Resume at the next sorted ID if the cursor account became unavailable.
                start = next((n for n, aid in enumerate(pool) if aid >= (cursor or "")), 0)
                ordered = pool[start:] + pool[:start]
                chosen_id = next((
                    aid for aid in ordered if self.get_in_flight(aid) <
                    account_concurrency_limit(account_id=aid, tier=by_id[aid].tier)
                ), None)
                if chosen_id is None:
                    chosen_id = min(ordered, key=self.get_in_flight)
                chosen = by_id[chosen_id]


                # 派号即推进：不依赖 success 事件（历史上有 success 被世代检查丢弃，
                # 导致指针永远不动、同一模型死磕同一个号）。每次派号只推进一次，
                # 因为 ensure_active_account 只在 attempt==0 时调用本方法。
                next_id = pool[(pool.index(chosen.id) + 1) % len(pool)]
                self._model_cursor[key] = next_id
                logger.info(
                    "分模型轮换: model=%s 派给 %s → 下次 %s",
                    key,
                    chosen.id,
                    next_id,
                )
                return chosen

            # 多维软打分选优
            best_account, _ = min(
                valid_candidates,
                key=lambda item: self._score_candidate(
                    item[0], item[1], model, current_account_id
                ),
            )
            if current_account_id and best_account.id != current_account_id:
                logger.debug(
                    "调度选中候选账号: %s -> %s, model=%s, tier=%s",
                    current_account_id,
                    best_account.id,
                    model,
                    best_account.tier,
                )
            return best_account

    def advance_model_cursor(self, model: str | None, account_id: str) -> None:
        """把「该模型」的号池指针移到下一个账号（只影响这一个模型）。

        派号时已经自动推进。仅供显式调整内存指针，不持久化。

        池顺序优先取 `_model_pool`（get_next_account 本次实际使用的、已按
        tier/分组过滤的池），避免用全量账号池推进导致指针落到该模型不可用的号上。
        """
        key = normalize_model_key(model) or "general"
        all_ids = sorted(
            a.id for a in self._store.list_accounts() if getattr(a, "enabled", True)
        )
        pool = self._model_pool.get(key) or []
        # 缓存的池若已失效（账号被删/禁用），回退到全量池
        if not pool or any(pid not in all_ids for pid in pool):
            pool = all_ids
        if not pool:
            return
        if account_id in pool:
            nxt = pool[(pool.index(account_id) + 1) % len(pool)]
        else:
            nxt = pool[0]
        previous = self._model_cursor.get(key)
        self._model_cursor[key] = nxt
        if previous != nxt:
            logger.info(
                "分模型轮换推进: model=%s, 用 %s → 下次 %s", model, account_id, nxt
            )

    def get_model_cursor(self, model: str | None) -> str | None:
        return self._model_cursor.get(normalize_model_key(model) or "general")

    def get_all_model_cursors(self) -> dict[str, str]:
        """返回 {模型: 下次该用的账号 id}，供控制台展示。"""
        return dict(self._model_cursor)

    def get_quota_matrix(self, models: list[str] | None = None) -> dict[str, object]:
        """生成「账号 × 全系列模型」实时配额效用矩阵（含次数上限、Token 上限与订阅档位准入）。"""
        from aistudio_api.infrastructure.account.cookie_parser import (
            normalize_benefit_tier,
        )
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
            get_configured_tier_quotas,
        )
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        rot_cfg = get_configured_rotator_settings()
        strategy = str(rot_cfg.get("strategy") or "per_model_round_robin").strip().lower()
        current_la = get_pacific_date_key()
        now = time.time()

        from aistudio_api.application.gggateway_catalog import (
            GGGATEWAY_BASE_MODELS,
            canonical_upstream_model,
        )

        catalog = [
            (spec.upstream_model, spec.pg_id, spec.min_tier)
            for spec in GGGATEWAY_BASE_MODELS
        ]
        default_models = [c[0] for c in catalog]
        label_map = {c[0]: c[1] for c in catalog}
        req_tier_map = {c[0]: c[2] for c in catalog}

        # Enrich required tiers dynamically from live model_discovery when available
        for m_id in list(default_models):
            try:
                disc_req = model_discovery.get_required_tier(m_id)
                if disc_req:
                    req_tier_map[m_id] = disc_req
            except Exception:
                pass

        requested = {canonical_upstream_model(m) for m in models or []}
        observed = [m for m in default_models if not models or m in requested]

        def _tier_allows(model_name: str, tier_str: str) -> tuple[bool, str]:
            norm_tier = normalize_benefit_tier(tier_str).lower()
            try:
                allowed_by_disc = model_discovery.is_model_allowed_for_tier(model_name, tier_str)
            except Exception:
                allowed_by_disc = True
            req_t = req_tier_map.get(model_name, "")
            if not req_t:
                try:
                    req_t = model_discovery.get_required_tier(model_name) or "Free"
                except Exception:
                    req_t = "Free"
            if req_t == "Ultra" and norm_tier not in ("ultra", "ultra_20x"):
                return False, "Ultra"
            if req_t == "Pro" and norm_tier not in ("pro", "ultra", "ultra_20x"):
                return False, "Pro"
            return bool(allowed_by_disc), req_t or "Free"

        rows: list[dict[str, object]] = []
        pool_totals: dict[str, dict[str, object]] = {
            m: {
                "label": label_map.get(m, m),
                "required_tier": req_tier_map.get(m, "Free"),
                "used": 0,
                "limit": 0,
                "remaining": 0,
                "tokens_used": 0,
                "token_limit": 0,
                "available_accounts": 0,
                "cooling_accounts": 0,
                "eligible_accounts": 0,
                "billable_used": 0,
                "settled_effective_remaining": 0,
                "effective_remaining": 0,
                "inflight_reqs": 0,
                "inflight_toks": 0,
                "min_benchmark_tokens": 0,
                "tokens_remaining": 0,
                "daily_exhausted_accounts": 0,
            }
            for m in observed
        }

        for acc in self._store.list_accounts():
            st = self._stats.get(acc.id, AccountStats(account_id=acc.id))
            st._check_date_reset(current_la)
            tier_str = getattr(acc, "tier", "Free") or "Free"
            cells: dict[str, dict[str, object]] = {}
            for m in observed:
                norm_m = normalize_model_key(m) or m
                m_st = st.daily_models.get(norm_m)
                supported, req_tier = _tier_allows(norm_m, tier_str)
                bucket = self.evaluate_account_model_bucket(acc.id, norm_m, tier_str)
                used = int(bucket["billable_used"])
                tok_used = int(bucket["tokens_used"])
                daily_lim = int(bucket["daily_limit"]) if supported else 0
                tok_lim = int(bucket["token_limit"]) if supported else 0
                rem = max(0, daily_lim - used)
                rem_pct = round((rem / max(1, daily_lim)) * 100.0, 1) if supported else 0.0
                tok_rem_pct = (
                    round((max(0, tok_lim - tok_used) / max(1, tok_lim)) * 100.0, 1)
                    if (supported and tok_lim > 0)
                    else None
                )
                cd_rem = max(0, math.ceil(st._model_cooldown_until(norm_m) - now))
                acc_avail = bool(supported and bucket["available"])
                if not acc_avail:
                    bucket["settled_effective_remaining"] = bucket["effective_remaining"] = 0
                cells[m] = {
                    **bucket,
                    "daily_limit": daily_lim,
                    "cooldown_reason": m_st.cooldown_reason if m_st and cd_rem else "",
                    "cooldown_pt_date": m_st.cooldown_pt_date if m_st and cd_rem else "",
                    "supported": supported,
                    "required_tier": req_tier,
                    "used": used,
                    "limit": daily_lim,
                    "remaining": rem,
                    "remaining_pct": rem_pct,
                    "tokens_used": tok_used,
                    "token_limit": tok_lim,
                    "token_remaining_pct": tok_rem_pct,
                    "cooldown_remaining": cd_rem,
                    "drip_mode": bool(m_st.drip_mode) if m_st else False,
                    "available": acc_avail,
                }
                if supported and acc.enabled:
                    pt = pool_totals[m]
                    for key, amount in (
                        ("eligible_accounts", 1), ("used", used), ("limit", daily_lim),
                        ("remaining", rem if acc_avail else 0),
                        ("tokens_used", tok_used), ("token_limit", tok_lim),
                        ("tokens_remaining", max(0, tok_lim - tok_used) if acc_avail else 0),
                        ("available_accounts", int(acc_avail)), ("cooling_accounts", int(cd_rem > 0)),
                    ):
                        pt[key] = int(pt[key]) + amount
                    for key in ("billable_used", "settled_effective_remaining", "effective_remaining",
                                "inflight_reqs", "inflight_toks"):
                        pt[key] = int(pt[key]) + int(bucket[key])
                    benchmark = int(bucket["benchmark_tokens"])
                    if benchmark:
                        pt["min_benchmark_tokens"] = min(
                            int(pt["min_benchmark_tokens"]) or benchmark, benchmark
                        )
                    if (cd_rem and m_st and m_st.cooldown_reason == "daily_quota"
                            and m_st.cooldown_pt_date == current_la):
                        pt["daily_exhausted_accounts"] = int(pt["daily_exhausted_accounts"]) + 1

            rows.append(
                {
                    "account_id": acc.id,
                    "name": acc.name or acc.email or acc.id,
                    "email": acc.email or "",
                    "tier": tier_str,
                    "enabled": bool(acc.enabled),
                    "session_expired": bool(st.session_expired),
                    "verification_required": bool(st.verification_required),
                    "auth_errors": st.auth_errors,
                    "last_auth_error": st.last_auth_error,
                    "last_auth_verified_at": st.last_auth_verified_at,
                    "restricted_remaining": max(0, int(st.restricted_until - now))
                    if st.restricted_until > now
                    else 0,
                    "models": cells,
                }
            )

        for totals in pool_totals.values():
            totals["all_daily_exhausted"] = bool(
                totals["eligible_accounts"] and
                totals["daily_exhausted_accounts"] == totals["eligible_accounts"]
            )

        tier_ref: dict[str, object] = {}
        try:
            tier_ref = get_configured_tier_quotas()
        except Exception:
            tier_ref = {}

        return {
            "strategy": strategy,
            "pt_date": current_la,
            "models": observed,
            "model_labels": label_map,
            "accounts": rows,
            "pool_totals": pool_totals,
            "tier_quotas": tier_ref,
        }

    def mark_auth_verified(self, account_id: str, ts: float | None = None) -> None:
        """记录已确认的鉴权时间，不计入推理请求数。"""
        if not _account_store_mod.is_primary_write_allowed():
            return
        verified_at = time.time() if ts is None else ts
        stats = self.get_account_stats(account_id)
        if stats and math.isfinite(verified_at) and verified_at > stats.last_auth_verified_at:
            stats.last_auth_verified_at = verified_at
            self._schedule_debounced_save()

    def record_success(
        self,
        account_id: str,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        *,
        attempt_pt_date: str | None = None,
        update_health: bool = True,
    ) -> None:
        if not _account_store_mod.is_primary_write_allowed():
            return
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self._stats[account_id].record_success(
            model, usage=usage, attempt_pt_date=attempt_pt_date, update_health=update_health
        )
        # 指针已在 get_next_account 派号时推进，这里不再推进（否则一次请求走两格）。
        self._schedule_debounced_save()

    def record_partial_usage(
        self,
        account_id: str,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        *,
        attempt_pt_date: str | None = None,
        had_error: bool = False,
    ) -> None:
        st = self.get_account_stats(account_id)
        if st:
            st.record_partial_usage(
                model, usage, attempt_pt_date=attempt_pt_date, had_error=had_error
            )
            self._schedule_debounced_save()

    def record_rate_limited(
        self,
        account_id: str,
        model: str | None = None,
        *,
        message: str | None = None,
        reset_seconds: int | None = None,
    ) -> None:
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self._stats[account_id].record_rate_limited(
            model, message=message, reset_seconds=reset_seconds
        )
        left = self._stats[account_id].get_cooldown_remaining(model)
        logger.warning(
            "账号 %s 触发 429 限流: model=%s, 冷却 %d 秒（%.1f 小时）",
            account_id,
            model or "all",
            int(left),
            left / 3600,
        )
        self.save_state()

    def record_error(self, account_id: str, model: str | None = None) -> None:
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self._stats[account_id].record_error(model)
        self.save_state()

    def record_auth_error(
        self,
        account_id: str,
        model: str | None = None,
    ) -> None:
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self._stats[account_id].record_auth_error(model)
        logger.warning(
            "账号 %s 触发 HTTP 403",
            account_id,
        )
        self.save_state()

    def record_session_expired(
        self,
        account_id: str,
        model: str | None = None,
        *,
        reason: str = "",
    ) -> None:
        if not _account_store_mod.is_primary_write_allowed():
            return
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self._stats[account_id].record_session_expired(model, reason=reason)
        logger.error("账号 %s 登录态失效，已隔离", account_id)
        self.save_state()

    def record_restricted(
        self,
        account_id: str,
        *,
        reason: str = "",
        hours: float = 2.0,
    ) -> None:
        """Only service restrictions use a timed account-wide lock."""
        from aistudio_api.domain.errors import (
            is_account_verification_required_payload,
            is_region_restricted_payload,
        )

        if is_region_restricted_payload(reason):
            self.trigger_region_emergency_stop(reason)
            return
        if is_account_verification_required_payload(reason):
            self.record_verification_required(account_id, reason)
            return
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self._stats[account_id].record_restricted(reason=reason, hours=hours)
        self.save_state()

    def clear_restricted(self, account_id: str) -> bool:
        """手动解除账号的服务受限冷却状态。"""
        st = self._stats.get(account_id)
        if st is None:
            return False
        st.restricted_until = 0.0
        st.restricted_reason = ""
        self.save_state()
        return True


    def clear_cooldown(
        self, account_id: str, model: str | None = None, *,
        clear_auth_flags: bool = False, clear_emergency_stop: bool = False,
    ) -> None:
        stats = self._stats.setdefault(account_id, AccountStats(account_id))
        stats.clear_cooldown(model, clear_auth_flags=clear_auth_flags)
        if clear_emergency_stop:
            self._reset_region()
        self.save_state()

    def clear_all_cooldowns(
        self, *, clear_auth_flags: bool = False, clear_emergency_stop: bool = False,
    ) -> None:
        for stats in self._stats.values():
            stats.clear_cooldown(clear_auth_flags=clear_auth_flags)
        if clear_emergency_stop:
            self._reset_region()
        self.save_state()

    def add_account(self, account_id: str) -> None:
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        self.save_state()

    def _purge_ids_from_pools(self, account_ids: set[str]) -> None:
        """从统计与分模型号池/指针中移除指定账号。"""
        if not account_ids:
            return
        for acc_id in account_ids:
            self._stats.pop(acc_id, None)
        for model_key, pool in list(self._model_pool.items()):
            self._model_pool[model_key] = [
                acc_id for acc_id in pool if acc_id not in account_ids
            ]
        for model_key, cursor_id in list(self._model_cursor.items()):
            if cursor_id in account_ids:
                remaining = self._model_pool.get(model_key) or []
                if remaining:
                    self._model_cursor[model_key] = remaining[0]
                else:
                    self._model_cursor.pop(model_key, None)

    def remove_account(self, account_id: str) -> None:
        self._purge_ids_from_pools({account_id})
        self.save_state()

    def cleanup_ghost_accounts(self) -> list[str]:
        """清理已从 AccountStore 中删除但仍残留在 rotator_state 中的幽灵账号与残留指针。"""
        existing_ids = {a.id for a in self._store.list_accounts()}
        ghost_ids = [
            acc_id for acc_id in list(self._stats.keys()) if acc_id not in existing_ids
        ]
        cursor_ghost_ids = {
            cid
            for cid in self._model_cursor.values()
            if cid and cid not in existing_ids
        }
        pool_ghost_ids = {
            pid
            for pool in self._model_pool.values()
            for pid in pool
            if pid and pid not in existing_ids
        }
        all_ghosts = set(ghost_ids) | cursor_ghost_ids | pool_ghost_ids
        if all_ghosts:
            self._purge_ids_from_pools(all_ghosts)
            logger.info(
                "清理已删除账号残留状态: count=%d, ids=%s",
                len(all_ghosts),
                sorted(all_ghosts),
            )
            self.save_state()
        return sorted(all_ghosts)


_rotator: AccountRotator | None = None


def init_rotator(account_store: AccountStore) -> AccountRotator:
    global _rotator
    _rotator = AccountRotator(account_store)
    return _rotator
