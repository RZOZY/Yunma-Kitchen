"""Account rotation and sticky dispatch for multi-account management."""

from __future__ import annotations

import asyncio
import json
import math
import random as random
import re
import time
import uuid as uuid
from dataclasses import asdict as asdict, dataclass as dataclass, field as field, replace as replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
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

from .rotator_matrix import RotatorMatrixMixin as _RotatorMatrixMixin
from .rotator_models import (
    AccountModelDailyStats as AccountModelDailyStats,
    AccountStats as AccountStats,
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

    def get_account_stats(self, account_id: str) -> AccountStats | None:
        """获取指定账号的统计对象。"""
        stats = self._stats.get(account_id)
        if stats is None and any(
            a.id == account_id for a in self._store.list_accounts()
        ):
            stats = AccountStats(account_id=account_id)
            self._stats[account_id] = stats
        return stats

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
