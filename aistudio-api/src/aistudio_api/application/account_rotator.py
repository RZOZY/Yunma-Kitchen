"""Account rotation, admission and per-attempt quota reservations."""

from __future__ import annotations

import asyncio
import json
import math
import os
import random as random
import re
import secrets
import time
from dataclasses import asdict as asdict
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aistudio_api.config import resolve_rotator_state_file, settings
from aistudio_api.infrastructure.account import account_store as _account_store_mod
from aistudio_api.infrastructure.utils.common import atomic_write_json

if TYPE_CHECKING:
    from aistudio_api.infrastructure.account.account_store import (
        AccountMeta as AccountMeta,
        AccountStore,
    )
from aistudio_api.infrastructure.gateway.model_defaults import normalize_model_name
from aistudio_api.infrastructure.utils.logger import get_logger

from .gggateway_catalog import capacity_tier
from .model_lock_healing import ModelLockHealing
from .request_log import request_lease_id
from .rotator_matrix import BenchmarkBucket, RotatorMatrixMixin as _RotatorMatrixMixin
from .rotator_models import (
    AccountModelDailyStats as AccountModelDailyStats,
    AccountStats as AccountStats,
    AttemptReservation as AttemptReservation,
    CARBON,
    _GenerationQueue,
)
from .rotator_scoring import RotatorScoringMixin as _RotatorScoringMixin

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


class AccountRotator(_RotatorScoringMixin, _RotatorMatrixMixin):
    """账号调度管理器。

    核心流程：
    1. 候选过滤（使能开关、登录态、分组、订阅要求、429 冷却）；
    2. 基于双轴余量、车道与请求大小的原子预占；
    3. 业务分组与方案预设。
    """

    def __init__(self, account_store: AccountStore) -> None:
        self._store = account_store
        self.region_emergency_stop = False
        self.region_emergency_reason = ""
        self.region_emergency_at = 0.0
        self._stats: dict[str, AccountStats] = {}
        self._settled_pt_date = get_pacific_date_key()
        self._settled_lease_ids: set[str] = set()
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
        self._carbon_in_flight: dict[str, int] = {}
        self._generation_queue = _GenerationQueue()
        self._benchmarks: dict[str, BenchmarkBucket] = {}
        self._benchmark_cache: dict[str, tuple[str, float, int]] = {}
        self.state_epoch = secrets.token_hex(6)
        self.state_version = 0
        self.model_lock_healing = ModelLockHealing()
        self._reconciled_count = 0
        self._auto_downgrades = 0
        self._auto_upgrades = 0
        self._last_reconcile_at = 0.0
        self._lock = asyncio.Lock()
        self._last_saved_time: float = 0.0
        self._save_task: asyncio.Task[None] | None = None
        self.load_state()
        self.cleanup_ghost_accounts()
        for account in self._store.list_accounts():
            if account.id not in self._stats:
                self._stats[account.id] = AccountStats(account_id=account.id)

    def _leases_for_day(self, pt_date: str) -> set[str]:
        if self._settled_pt_date != pt_date:
            self._settled_pt_date = pt_date
            self._settled_lease_ids.clear()
        return self._settled_lease_ids

    @property
    def settled_lease_ids(self) -> set[str]:
        return self._leases_for_day(get_pacific_date_key())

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
                today = get_pacific_date_key()
                leases = self._leases_for_day(today)
                leases.clear()
                settled = data.get("__settled_leases__")
                if isinstance(settled, dict) and settled.get("pt_date") == today:
                    ids = settled.get("ids")
                    if isinstance(ids, list):
                        leases.update(item.strip() for item in ids if isinstance(item, str) and item.strip())
                benchmarks = data.get("__benchmarks__")
                if isinstance(benchmarks, dict):
                    self._benchmarks.clear()
                    self._benchmark_cache.clear()
                    for model, raw_bucket in benchmarks.items():
                        if isinstance(raw_bucket, dict):
                            bucket = BenchmarkBucket.from_dict(raw_bucket, today)
                            if bucket is not None:
                                self._benchmarks[model] = bucket
                                self._benchmark_bucket(model, today)
                for acc_id, item in data.items():
                    if acc_id in ("__model_cursor__", "__benchmarks__", "__settled_leases__"):
                        continue
                    if acc_id == "__region__" and isinstance(item, dict):
                        self.region_emergency_stop = bool(item.get("region_emergency_stop"))
                        self.region_emergency_reason = str(item.get("region_emergency_reason") or "")
                        self.region_emergency_at = float(item.get("region_emergency_at") or 0)
                        continue
                    if isinstance(item, dict):
                        stats = AccountStats.from_dict(item)
                        stats._check_date_reset(today)
                        self._stats[str(acc_id)] = stats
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
            today = get_pacific_date_key()
            payload: dict[str, object] = {}
            for acc_id, stats in self._stats.items():
                stats._check_date_reset(today)
                payload[acc_id] = stats.to_dict()
            payload["__settled_leases__"] = {
                "pt_date": today, "ids": sorted(self._leases_for_day(today)),
            }
            payload["__benchmarks__"] = {
                model: self._benchmark_bucket(model, today).to_dict() for model in self._benchmarks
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

    @staticmethod
    def _launch_stagger_sec() -> float:
        raw = os.getenv("AISTUDIO_MIN_LAUNCH_INTERVAL_SEC")
        return max(0.0, float(raw) if raw not in (None, "") else settings.min_launch_interval_sec)

    async def reserve_attempt(
        self, model: str, w_plus: int = 0, *,
        preferred_account_id: str | None = None,
        target_account_id: str | None = None,
        required_tiers: tuple[str, ...] | None = None,
        excluded_ids: set[str] | None = None,
        timeout_sec: float | None = None,
    ) -> AttemptReservation:
        """Recompute the full eligible pool and commit all counters under one lock."""
        from aistudio_api.infrastructure.gateway.model_defaults import get_pool_capacity_settings

        norm_m = normalize_model_key(model) or "general"
        w_plus = max(0, int(w_plus))
        if timeout_sec is None:
            key = "ultra_queue_timeout_sec" if norm_m == CARBON else "queue_timeout_sec"
            timeout_sec = float(get_pool_capacity_settings()[key])

        def try_reserve() -> AttemptReservation | None:
            pt_date = get_pacific_date_key()
            account = self._select_attempt(
                norm_m, pt_date, w_plus, preferred_account_id,
                required_tiers, excluded_ids, target_account_id,
            )
            if account is None:
                return None
            aid = account.id
            stats = self._stats[aid]
            interval = self._launch_stagger_sec()
            launch_at = max(time.monotonic(), stats.next_launch_ts)
            stats.next_launch_ts = launch_at + interval
            self.increment_in_flight(aid)
            if norm_m == CARBON:
                self._carbon_in_flight[aid] = self._carbon_in_flight.get(aid, 0) + 1
            self.acquire_model_inflight(aid, norm_m, attempt_pt_date=pt_date, est_tokens=w_plus)
            return AttemptReservation(self, aid, norm_m, pt_date, w_plus, launch_at, interval)

        async with asyncio.timeout(timeout_sec):
            return await self._generation_queue.acquire(self._lock, norm_m == CARBON, try_reserve)

    def _release_attempt(self, lease: AttemptReservation) -> None:
        aid = lease.account_id
        self.decrement_in_flight(aid)
        if lease.norm_m == CARBON:
            self._carbon_in_flight[aid] -= 1
            if not self._carbon_in_flight[aid]:
                del self._carbon_in_flight[aid]
        self.release_model_inflight(
            aid, lease.norm_m, attempt_pt_date=lease.pt_date, est_tokens=lease.w_plus,
        )
        self._generation_queue.notify()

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

    def get_account_stats(self, account_id: str) -> AccountStats | None:
        """获取指定账号的统计对象。"""
        stats = self._stats.get(account_id)
        if stats is None and any(
            a.id == account_id for a in self._store.list_accounts()
        ):
            stats = AccountStats(account_id=account_id)
            self._stats[account_id] = stats
        return stats

    def state_version_token(self) -> str:
        return f"{self.state_epoch}:{self.state_version}"

    def bump_state_version(self) -> int:
        self.state_version += 1
        self._generation_queue.notify()
        return self.state_version

    def mark_model_locked(
        self, account_id: str, model: str, reason: str = "model_locked",
    ) -> int:
        """Isolate one normalized model and return the backoff in seconds."""
        stats = self._stats.setdefault(account_id, AccountStats(account_id))
        row = stats.get_model_daily(model)
        row.model_locked_strikes += 1
        delay = (900, 1800, 7200)[min(row.model_locked_strikes, 3) - 1]
        row.model_locked_until = time.time() + delay
        row.model_locked_reason = (reason or "model_locked")[:200]
        self.bump_state_version()
        self.save_state()
        return delay

    def clear_model_lock(self, account_id: str, model: str) -> bool:
        stats = self._stats.get(account_id)
        if stats is None:
            return False
        row = stats.daily_models.get(normalize_model_key(model) or "general")
        if not row or not (row.model_locked_until or row.model_locked_strikes):
            return False
        row.clear_model_lock()
        self.bump_state_version()
        self.save_state()
        return True

    def record_tier_reconcile(
        self, account_id: str, old_tier: str, new_tier: str | None, *, checked_at: float | None = None,
    ) -> None:
        """Record a confirmed store reconciliation. Unknown probes confer no benefits."""
        if not new_tier:
            return
        self._reconciled_count += 1
        self._last_reconcile_at = time.time() if checked_at is None else checked_at
        if old_tier == new_tier:
            return
        ranks = {"free": 0, "pro": 1, "ultra": 2}
        delta = ranks[capacity_tier(new_tier)] - ranks[capacity_tier(old_tier)]
        if delta < 0:
            self._auto_downgrades += 1
        elif delta > 0:
            self._auto_upgrades += 1
            stats = self._stats.get(account_id)
            if stats:
                stats._check_date_reset(get_pacific_date_key())
                for model, row in stats.daily_models.items():
                    if (row.model_locked_until or row.model_locked_strikes) and self._tier_allowed(model, new_tier):
                        row.clear_model_lock()
        self.bump_state_version()
        self.save_state()

    def healing_summary(self) -> dict[str, int | float]:
        now = time.time()
        day = get_pacific_date_key(now)
        active = sum(
            row.model_locked_until > now
            for stats in self._stats.values() if stats.daily_date_la == day
            for row in stats.daily_models.values()
        )
        return {
            "reconciled_count": self._reconciled_count,
            "auto_downgrades": self._auto_downgrades,
            "auto_upgrades": self._auto_upgrades,
            "active_model_locks": active,
            "last_reconcile_at": self._last_reconcile_at,
        }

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
            self.bump_state_version()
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
        self.bump_state_version()
        self.save_state()

    def mark_auth_verified(self, account_id: str, ts: float | None = None) -> None:
        """记录已确认的鉴权时间，不计入推理请求数。"""
        if not _account_store_mod.is_primary_write_allowed():
            return
        verified_at = time.time() if ts is None else ts
        stats = self.get_account_stats(account_id)
        if stats and math.isfinite(verified_at) and verified_at > stats.last_auth_verified_at:
            stats.last_auth_verified_at = verified_at
            self._schedule_debounced_save()

    def _commit_usage(self, pt_date: str, lease_id: str | None) -> None:
        # The shared event dispatcher also serves callers without a gateway lease.
        key = (request_lease_id.get() if lease_id is None else lease_id).strip()
        if key:
            self._leases_for_day(pt_date).add(key)
        self._schedule_debounced_save()

    def record_success(
        self,
        account_id: str,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        *,
        attempt_pt_date: str | None = None,
        update_health: bool = True,
        lease_id: str | None = None,
    ) -> None:
        if not _account_store_mod.is_primary_write_allowed():
            return
        current_la = get_pacific_date_key()
        if attempt_pt_date is not None and attempt_pt_date != current_la:
            return
        if account_id not in self._stats:
            self._stats[account_id] = AccountStats(account_id=account_id)
        stats = self._stats[account_id]
        before = stats.total_requests
        stats.record_success(
            model, usage=usage, attempt_pt_date=current_la, update_health=update_health
        )
        if stats.total_requests == before:
            return  # PT midnight between the outer check and the counter update.
        if model and usage:
            total = max(
                int(str(usage.get("total_tokens") or 0)),
                int(str(usage.get("prompt_tokens") or 0)) + int(str(usage.get("completion_tokens") or 0)),
            )
            if total > 0:
                key = normalize_model_key(model) or "general"
                self._benchmark_bucket(key, current_la).append(total)
        self._commit_usage(stats.daily_date_la, lease_id)

    def record_partial_usage(
        self,
        account_id: str,
        model: str | None = None,
        usage: dict[str, object] | None = None,
        *,
        attempt_pt_date: str | None = None,
        had_error: bool = False,
        lease_id: str | None = None,
    ) -> None:
        if not _account_store_mod.is_primary_write_allowed():
            return
        current_la = get_pacific_date_key()
        if attempt_pt_date is not None and attempt_pt_date != current_la:
            return
        st = self.get_account_stats(account_id)
        if st:
            before = st.total_requests
            st.record_partial_usage(
                model, usage, attempt_pt_date=current_la, had_error=had_error
            )
            if st.total_requests != before:
                self._commit_usage(st.daily_date_la, lease_id)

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
        self.bump_state_version()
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
        self.bump_state_version()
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
        self.bump_state_version()
        self.save_state()

    def clear_restricted(self, account_id: str) -> bool:
        """手动解除账号的服务受限冷却状态。"""
        st = self._stats.get(account_id)
        if st is None:
            return False
        st.restricted_until = 0.0
        st.restricted_reason = ""
        self.bump_state_version()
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
        self.bump_state_version()
        self.save_state()

    def clear_all_cooldowns(
        self, *, clear_auth_flags: bool = False, clear_emergency_stop: bool = False,
    ) -> None:
        for stats in self._stats.values():
            stats.clear_cooldown(clear_auth_flags=clear_auth_flags)
        if clear_emergency_stop:
            self._reset_region()
        self.bump_state_version()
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
