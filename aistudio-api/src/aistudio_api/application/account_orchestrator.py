"""Account failover and concurrency orchestration."""

from __future__ import annotations

import asyncio
import math
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from aistudio_api.api.state import runtime_state
from aistudio_api.domain.errors import UltraBusyYieldToProError
from aistudio_api.infrastructure.gateway.model_defaults import get_pool_capacity_settings
from aistudio_api.infrastructure.gateway.session import GatewaySession, SessionContext
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("orchestrator")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        return default


MAX_RETRIES = _env_int("AISTUDIO_MAX_RETRIES", 3)
PER_ACCOUNT_CONCURRENCY = _env_int("AISTUDIO_PER_ACCOUNT_CONCURRENCY", 4)

_switch_lock: asyncio.Lock | None = None
_switch_lock_loop: asyncio.AbstractEventLoop | None = None
_last_switch_time: float = 0.0


def is_ultra_account(account_id: str | None = None, tier: str | None = None) -> bool:
    from aistudio_api.infrastructure.account.cookie_parser import normalize_benefit_tier

    if not tier and account_id:
        for source in (runtime_state.account_service, getattr(runtime_state.rotator, "_store", None)):
            lookup = getattr(source, "get_account", None)
            if lookup:
                tier = getattr(lookup(account_id), "tier", None)
                if tier:
                    break
    return bool(tier) and normalize_benefit_tier(tier).lower() in {"ultra", "ultra_20x"}


def account_concurrency_limit(account_id: str | None = None, tier: str | None = None) -> int:
    if is_ultra_account(account_id, tier):
        default = max(1, int(get_pool_capacity_settings().get("ultra_per_account_concurrency", 1)))
        return _env_int("AISTUDIO_ULTRA_PER_ACCOUNT_CONCURRENCY", default)
    if PER_ACCOUNT_CONCURRENCY != 4 or os.getenv("AISTUDIO_PER_ACCOUNT_CONCURRENCY"):
        return PER_ACCOUNT_CONCURRENCY
    return max(1, int(get_pool_capacity_settings()["per_account_concurrency"]))


class _SlotWaiter:
    __slots__ = ("is_carbon", "seq", "granted", "fut")

    def __init__(self, is_carbon: bool, seq: int, fut: asyncio.Future[bool]) -> None:
        self.is_carbon = is_carbon
        self.seq = seq
        self.granted = False
        self.fut = fut


class _GenerationQueue:
    def __init__(self) -> None:
        self.active = 0
        self.active_carbon = 0
        self.waiters: list[_SlotWaiter] = []
        self._seq = 0

    @property
    def waiting_carbon(self) -> int:
        return sum(1 for w in self.waiters if w.is_carbon and not w.fut.done())

    def drain_waiters(self, account_id: str) -> None:
        limit = account_concurrency_limit(account_id=account_id)
        is_ultra = is_ultra_account(account_id)
        while self.active < limit:
            # 严格优先唤醒 4C，同一优先级按入队顺序授予名额。
            eligible = next(
                (w for w in self.waiters if w.is_carbon and not w.fut.done()), None
            )
            if eligible is None:
                if is_ultra and self.active_carbon > 0:
                    break
                eligible = next((w for w in self.waiters if not w.fut.done()), None)
            if eligible is None:
                break
            self.waiters.remove(eligible)
            eligible.granted = True
            self.active += 1
            if eligible.is_carbon:
                self.active_carbon += 1
            eligible.fut.set_result(True)


_queues: dict[str, _GenerationQueue] = {}
_queue_loop: asyncio.AbstractEventLoop | None = None


def notify_capacity_change() -> None:
    for acc_id, queue in list(_queues.items()):
        queue.drain_waiters(acc_id)


@asynccontextmanager
async def acquire_account_generation_slot(
    account_id: str | None,
    *,
    model: str | None = None,
    spill_lease_id: str | None = None,
) -> AsyncIterator[None]:
    """按账号排队，Ultra 上的非 4C 请求仅可使用即时空闲名额。"""
    global _queue_loop
    check_region_emergency()
    if not account_id:
        yield
        return
    loop = asyncio.get_running_loop()
    if loop is not _queue_loop:
        _queues.clear()
        _queue_loop = loop
    queue = _queues.setdefault(account_id, _GenerationQueue())
    ultra = is_ultra_account(account_id)
    is_carbon = bool(model and "carbon" in model.lower())
    rotator = runtime_state.rotator
    if ultra and is_carbon and rotator is not None:
        rotator.invalidate_ultra_spills()
    if ultra and not is_carbon:
        limit = account_concurrency_limit(account_id=account_id)
        if (
            queue.active >= limit
            or queue.active_carbon > 0
            or queue.waiting_carbon > 0
            or (
                spill_lease_id is not None
                and rotator is not None
                and not rotator.is_ultra_spill_lease_valid(spill_lease_id)
            )
        ):
            raise UltraBusyYieldToProError("Ultra 繁忙或凭证无效，回退 Pro")

    waiter = _SlotWaiter(is_carbon, queue._seq, loop.create_future())
    queue._seq += 1
    queue.waiters.append(waiter)
    try:
        queue.drain_waiters(account_id)
        if not waiter.granted:
            settings = get_pool_capacity_settings()
            timeout_setting = (
                settings.get("ultra_queue_timeout_sec", 35) if ultra else settings["queue_timeout_sec"]
            )
            timeout = float(str(timeout_setting))
            try:
                await asyncio.wait_for(asyncio.shield(waiter.fut), timeout=timeout)
            except TimeoutError as exc:
                raise HTTPException(429, detail={
                    "message": (
                        "当前唯一 4C Ultra 灶台正由其他成员深思占用中，请约 1~2 分钟后再试（本次不扣饭票）。"
                        if ultra else "当前模型并发队列繁忙，请稍后重试。"
                    ),
                    "type": "rate_limit_exceeded",
                }) from exc
        check_region_emergency()
        if ultra and spill_lease_id and rotator is not None:
            rotator.confirm_ultra_spill(spill_lease_id)
        if rotator is not None and hasattr(rotator, "increment_in_flight"):
            rotator.increment_in_flight(account_id)
        try:
            yield
        finally:
            if rotator is not None and hasattr(rotator, "decrement_in_flight"):
                rotator.decrement_in_flight(account_id)
    finally:
        # 授予名额后、协程恢复前也可能被取消，统一在这里归还名额。
        if waiter.granted:
            queue.active = max(0, queue.active - 1)
            if is_carbon:
                queue.active_carbon = max(0, queue.active_carbon - 1)
            queue.drain_waiters(account_id)
        else:
            if waiter in queue.waiters:
                queue.waiters.remove(waiter)
            if not waiter.fut.done():
                waiter.fut.cancel()
            queue.drain_waiters(account_id)


def _get_switch_lock() -> asyncio.Lock:
    global _switch_lock, _switch_lock_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if _switch_lock is None or _switch_lock_loop is not loop:
        _switch_lock = asyncio.Lock()
        _switch_lock_loop = loop
    return _switch_lock


def _is_session_bound_to_account(account_id: str) -> bool:
    """注册表目标、凭据路径、Cookie 代际、登录索引和权益一致时才能复用会话。"""
    account_service = runtime_state.account_service
    client = runtime_state.client
    if account_service is None or client is None or client.session is None:
        return False
    account = account_service.get_active_account()
    context = client.session.active_context
    if (
        account is None
        or account.id != account_id
        or not account.enabled
        or not isinstance(context, SessionContext)
        or not client.session.is_ready
        or not context.cookies
    ):
        return False
    auth_path = account_service.get_account_auth_path(account_id)
    if auth_path is None or context.auth_file != str(auth_path):
        return False
    from aistudio_api.infrastructure.account.cookie_parser import normalize_benefit_tier

    return bool(
        context.cookie_id == (account.cookie_id or "")
        and context.auth_user == (account.auth_user or "0")
        and normalize_benefit_tier(context.tier) == normalize_benefit_tier(account.tier)
    )


def _clear_gateway_context() -> None:
    """无可用目标时清空内存凭据，禁止旧的禁用会话继续被新请求使用。"""
    client = runtime_state.client
    if client is not None and client.session is not None:
        client.session.set_ready_context(SessionContext())


async def _ensure_bound_account(
    account_id: str, *, force_refresh: bool = False
) -> bool:
    """持有切号锁时完成实际会话交接，并验证激活结果。"""
    global _last_switch_time
    check_region_emergency()
    if not force_refresh and _is_session_bound_to_account(account_id):
        return True
    account_service = runtime_state.account_service
    client = runtime_state.client
    if account_service is None or client is None or client.session is None:
        _clear_gateway_context()
        return False
    account = account_service.get_account(account_id)
    if (
        account is None
        or not account.enabled
        or account_service.get_account_auth_path(account_id) is None
    ):
        _clear_gateway_context()
        return False
    try:
        result = await account_service.activate_account(account_id, client.session)
    except Exception:
        _clear_gateway_context()
        raise
    if result is None or not _is_session_bound_to_account(account_id):
        _clear_gateway_context()
        return False
    _last_switch_time = time.time()
    return True


def _clone_active_session_context() -> SessionContext | None:
    """在持有切号锁期间复制当前就绪会话快照，隔离后续并发切号或清空对在途请求的污染。"""
    client = runtime_state.client
    session = getattr(client, "session", None) if client is not None else None
    ctx = getattr(session, "active_context", None) if session is not None else None
    if not isinstance(ctx, SessionContext) or not ctx.is_usable():
        return None
    return SessionContext(
        auth_user=ctx.auth_user,
        auth_file=ctx.auth_file,
        tier=ctx.tier,
        cookies=dict(ctx.cookies),
        cookie_id=ctx.cookie_id,
        account_id=ctx.account_id,
    )


def check_region_emergency() -> None:
    rotator = runtime_state.rotator
    if getattr(rotator, "region_emergency_stop", False) is True:
        raise HTTPException(503, detail={
            "type": "region_blocked", "message": rotator.region_emergency_reason,
            **rotator.region_status(),
        })


async def _bind_selection(account_id: str, lease_id: str | None) -> SessionContext | None:
    """Transfer a pending lease to an isolated snapshot or refund it on bind failure."""
    rotator = runtime_state.rotator
    try:
        check_region_emergency()
        if not await _ensure_bound_account(account_id):
            return None
        ctx = _clone_active_session_context()
        if ctx is not None:
            ctx.spill_lease_id = lease_id
            lease_id = None
        return ctx
    finally:
        if lease_id and rotator is not None:
            rotator.cancel_ultra_spill(lease_id)


async def _try_switch_account_with_context(
    model: str | None = None,
    failed_account_id: str | None = None,
    required_tiers: tuple[str, ...] | list[str] | None = None,
    *,
    is_session_expired: bool = False,
    immediate: bool = False,
    expected_cookie_id: str | None = None,
    allow_ultra_spill: bool = False,
) -> tuple[bool, SessionContext | None]:
    """尝试切换到下一个对目标 model 可用的账号，并在锁内原子返回隔离的 SessionContext。"""
    global _last_switch_time
    check_region_emergency()
    entry_time = time.time()

    if model and not required_tiers:
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        tiers = model_discovery.get_required_tiers(model)
        if tiers:
            required_tiers = tuple(tiers)

    from aistudio_api.infrastructure.account.cookie_parser import normalize_benefit_tier

    allowed_tier_keys = (
        {normalize_benefit_tier(t).lower() for t in required_tiers}
        if required_tiers
        else set()
    )

    wait = 0.0
    for phase in range(2):
        if wait:
            await asyncio.sleep(wait)
        async with _get_switch_lock():
            check_region_emergency()
            rotator = runtime_state.rotator
            account_service = runtime_state.account_service
            client = runtime_state.client

            if rotator is None or account_service is None:
                _clear_gateway_context()
                return False, None

            current_active = account_service.get_active_account()
            current_id = current_active.id if current_active else None
            reusable = not (
                current_active and is_ultra_account(tier=current_active.tier)
                and "carbon" not in (model or "").lower()
            )

            # 等待切号锁期间可能已重新导入，旧认证结果不得处罚新代际。
            if (
                failed_account_id
                and expected_cookie_id is not None
                and not account_service.is_cookie_generation_current(
                    failed_account_id, expected_cookie_id
                )
            ):
                logger.info(
                    "忽略等待切号锁期间过期的认证结果: account=%s", failed_account_id
                )
                if (
                    current_active is not None
                    and current_id
                    and (
                        not allowed_tier_keys
                        or normalize_benefit_tier(current_active.tier).lower()
                        in allowed_tier_keys
                    )
                    and reusable and rotator.is_account_available(current_id, model=model)
                ):
                    ok = await _ensure_bound_account(current_id)
                    return ok, (_clone_active_session_context() if ok else None)
                # 忽略旧代际处罚，但仍须选择并绑定一个当前可用账号。
                failed_account_id = None
                is_session_expired = False

            # 当前代际的失效必须先记到失败账号，随后才能复用并发已切换的健康会话。
            if failed_account_id and is_session_expired:
                rotator.record_session_expired(failed_account_id, model=model)

            if client is None or client.session is None:
                return False, None

            # 双重检查 1：如果已有并发协程在 entry_time 之后完成切号或在位自愈刷新，且当前账号对该模型可用，则直接复用
            if (
                _last_switch_time >= entry_time
                and current_id
                and (not (immediate or is_session_expired) or current_id != failed_account_id)
                and (
                    not allowed_tier_keys
                    or (
                        current_active
                        and normalize_benefit_tier(current_active.tier).lower()
                        in allowed_tier_keys
                    )
                )
                and reusable and rotator.is_account_available(current_id, model=model)
            ):
                logger.info(
                    "复用并发已切换账号: account=%s, model=%s",
                    current_id,
                    model,
                )
                ok = await _ensure_bound_account(current_id)
                return ok, (_clone_active_session_context() if ok else None)
            # 双重检查 2：如果已经由并发协程切换到了新账号，且新账号对当前 model 可用，则直接复用
            if (
                failed_account_id
                and current_id
                and current_id != failed_account_id
                and (
                    not allowed_tier_keys
                    or (
                        current_active
                        and normalize_benefit_tier(current_active.tier).lower()
                        in allowed_tier_keys
                    )
                )
                and reusable and rotator.is_account_available(current_id, model=model)
            ):
                logger.info(
                    "复用并发已切换账号: account=%s, model=%s",
                    current_id,
                    model,
                )
                ok = await _ensure_bound_account(current_id)
                return ok, (_clone_active_session_context() if ok else None)
            if phase == 0 and not is_session_expired and not immediate:
                interval = float(get_pool_capacity_settings()["min_switch_interval_sec"])
                wait = min(5.0, interval - (time.time() - _last_switch_time))
                if wait > 0:
                    continue
            next_account = await rotator.get_next_account(
                model=model,
                current_account_id=current_id,
                failed_account_id=failed_account_id,
                required_tiers=required_tiers,
                is_session_expired=is_session_expired,
                allow_ultra_spill=allow_ultra_spill,
            )
            if next_account and getattr(next_account, "spill_lease_id", None):
                ctx = await _bind_selection(next_account.id, next_account.spill_lease_id)
                return ctx is not None, ctx
            check_region_emergency()
            if immediate and next_account and next_account.id == failed_account_id:
                return False, None
            if next_account is None:
                if is_session_expired:
                    logger.error(
                        "账号 %s 登录态失效且无备用账号可用",
                        failed_account_id,
                    )
                else:
                    logger.warning(
                        "无可用备用账号: model=%s, failed=%s",
                        model,
                        failed_account_id,
                    )
                _clear_gateway_context()
                return False, None

            if (
                current_id is None
                or next_account.id != current_id
                or not _is_session_bound_to_account(next_account.id)
            ):
                activated = await _ensure_bound_account(next_account.id, force_refresh=True)
                if activated:
                    _last_switch_time = time.time()
                    logger.info(
                        "切换账号: %s -> %s (tier=%s), model=%s",
                        current_id,
                        next_account.id,
                        next_account.tier,
                        model,
                    )
                return activated, (_clone_active_session_context() if activated else None)
            # 登录态失效严禁在原账号原地重试
            if is_session_expired and (
                failed_account_id == current_id or next_account.id == failed_account_id
            ):
                logger.error("账号 %s 登录态已失效，跳过原地重试", failed_account_id)
                _clear_gateway_context()
                return False, None

            # 单账号模式或所有其他账号均不可用时（非登录态失效，如偶发 403 鉴权波动），如果指定了 failed_account_id，强制刷新当前会话
            if failed_account_id and failed_account_id == current_id:
                logger.info(
                    "无其他备用账号，重置当前会话: account=%s",
                    current_id,
                )
                activated = await _ensure_bound_account(current_id, force_refresh=True)
                if activated:
                    _last_switch_time = time.time()
                return activated, (_clone_active_session_context() if activated else None)
            if (
                current_id
                and (
                    not allowed_tier_keys
                    or (
                        current_active
                        and normalize_benefit_tier(current_active.tier).lower()
                        in allowed_tier_keys
                    )
                )
                and reusable and rotator.is_account_available(current_id, model=model)
            ):
                ok = await _ensure_bound_account(current_id)
                return ok, (_clone_active_session_context() if ok else None)
            _clear_gateway_context()
            return False, None


async def try_switch_account(
    model: str | None = None,
    failed_account_id: str | None = None,
    required_tiers: tuple[str, ...] | list[str] | None = None,
    *,
    is_session_expired: bool = False,
    immediate: bool = False,
    expected_cookie_id: str | None = None,
) -> bool:
    """尝试切换到下一个对目标 model 可用的账号。防止并发级联切号。"""
    ok, _ = await _try_switch_account_with_context(
        model=model,
        failed_account_id=failed_account_id,
        required_tiers=required_tiers,
        is_session_expired=is_session_expired,
        immediate=immediate,
        expected_cookie_id=expected_cookie_id,
    )
    return ok


async def _resolve_active_session_context() -> SessionContext | None:
    """解析并返回当前活跃账号对应的内存 SessionContext 快照。"""
    client = runtime_state.client
    session = getattr(client, "session", None) if client is not None else None
    if not isinstance(session, GatewaySession):
        return None
    account_svc = runtime_state.account_service
    if account_svc is not None:
        active_acc = account_svc.get_active_account()
        if active_acc is not None:
            auth_path = account_svc.get_account_auth_path(active_acc.id)
            if auth_path is not None:
                return await session.transition_to_account(
                    str(auth_path), force_refresh=False
                )
    if session.is_ready:
        return session.active_context
    return None


def _rotator_strategy() -> str:
    """读取 config.yaml 的 rotator.strategy（每次现读，支持热重载）。"""
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_configured_rotator_settings,
    )

    try:
        cfg = get_configured_rotator_settings()
    except Exception:  # noqa: BLE001
        return "sticky"
    return str(cfg.get("strategy") or "per_model_round_robin").strip().lower()


def _cooldown_rate_limit_exception(
    model: str | None, *, allowed_tiers: set[str] | None = None, req_tier: str | None = None
) -> HTTPException | None:
    from aistudio_api.infrastructure.account.cookie_parser import normalize_benefit_tier

    account_svc = runtime_state.account_service
    rotator = runtime_state.rotator
    if not model or account_svc is None or rotator is None:
        return None
    list_accounts = getattr(account_svc, "list_accounts", None)
    get_stats = getattr(rotator, "get_account_stats", None)
    if not list_accounts or not get_stats:
        return None

    now = time.time()
    bjt = ZoneInfo("Asia/Shanghai")
    now_dt = datetime.fromtimestamp(now, bjt)
    cooling_deadlines = []
    for acc in list_accounts():
        if not getattr(acc, "enabled", True):
            continue
        if allowed_tiers is not None:
            if normalize_benefit_tier(getattr(acc, "tier", None)).lower() not in allowed_tiers:
                continue
        elif hasattr(rotator, "_tier_allowed") and not rotator._tier_allowed(model, getattr(acc, "tier", "")):
            continue
        stats = get_stats(acc.id)
        if (
            stats is None
            or getattr(stats, "session_expired", False)
            or getattr(stats, "verification_required", False)
            or getattr(stats, "restricted_until", 0.0) > now
        ):
            continue
        if hasattr(stats, "_check_date_reset"):
            try:
                from aistudio_api.application.account_rotator import get_pacific_date_key

                stats._check_date_reset(get_pacific_date_key(now))
            except TypeError:
                stats._check_date_reset()
        until = getattr(stats, "cooldown_until", 0)
        if getattr(stats, "quota_exhausted", False):
            midnight = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
            until = max(until, midnight.timestamp() + 86400)
        siblings = (
            stats._quota_siblings(model)
            if hasattr(stats, "_quota_siblings")
            else (model, model.removeprefix("models/"))
        )
        for sibling in siblings:
            m_stats = getattr(stats, "daily_models", {}).get(sibling)
            if m_stats is not None and m_stats.cooldown_until > now:
                until = max(until, m_stats.cooldown_until)
        if until > now:
            cooling_deadlines.append(until)

    if not cooling_deadlines:
        return None
    earliest_deadline = min(cooling_deadlines)
    rem_sec = max(1, math.ceil(earliest_deadline - now))
    deadline_dt = datetime.fromtimestamp(earliest_deadline, bjt)
    bjt_str = deadline_dt.strftime("%H:%M" if deadline_dt.date() == now_dt.date() else "%m-%d %H:%M")
    rem_hint = f"约 {max(1, round(rem_sec / 60))} 分钟" if rem_sec >= 60 else f"约 {rem_sec} 秒"
    if "carbon" in model.lower():
        label = "4C (Ultra)"
    elif req_tier:
        label = f"模型 '{model}' ({req_tier})"
    else:
        label = f"模型 '{model}'"
    return HTTPException(
        status_code=429,
        headers={"Retry-After": str(rem_sec)},
        detail={
            "message": (
                "所有 Ultra 账号均处于冷却或配额用尽中，请于次日 00:00 BJT 重试（本次不扣饭票）。"
                if allowed_tiers and allowed_tiers <= {"ultra", "ultra_20x"}
                else f"当前 {label} 上游配额已耗尽冷却中，预计北京时间 {bjt_str} 自动恢复（剩余{rem_hint}，本次不扣饭票）。"
            ),
            "type": "rate_limit_exceeded",
        },
    )


async def ensure_active_account(
    attempt: int, model: str | None = None, *, allow_ultra_spill: bool = False,
    excluded_ids: set[str] | None = None,
) -> SessionContext | None:
    """每次尝试核对真实会话绑定并返回 SessionContext 快照，权益不足时抢切，无可用账号时立即拒绝。"""
    check_region_emergency()
    account_svc = runtime_state.account_service
    rotator = runtime_state.rotator
    current = account_svc.get_active_account() if account_svc else None
    req_tier: str | None = None
    allowed_tiers: set[str] | None = None

    if excluded_ids:
        # A yielded Ultra slot must never be reacquired via sticky or concurrent reuse.
        if rotator is not None:
            async with _get_switch_lock():
                best = await rotator.get_next_account(
                    model=model, required_tiers=("Pro",), excluded_ids=excluded_ids,
                    allow_ultra_spill=False,
                )
                if best is not None:
                    ctx = await _bind_selection(best.id, None)
                    if ctx is not None:
                        return ctx
        raise HTTPException(503, detail="No available Pro account.")

    # 核心拦截：检测目标模型是否为 Paid 模型且当前账号层级不满足要求（含重试期间被并发请求切到 Free 的场景）
    if model:
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        if model_discovery.get_required_tiers(model) or model_discovery.is_paid_model(model):
            req_tier = model_discovery.get_required_tier(model)
            req_tiers = model_discovery.get_required_tiers(model)
            from aistudio_api.infrastructure.account.cookie_parser import (
                normalize_benefit_tier,
            )

            allowed_tiers = (
                {normalize_benefit_tier(t).lower() for t in req_tiers}
                if req_tiers
                else (
                    {"pro", "ultra", "ultra_20x"}
                    if req_tier == "Pro"
                    else {"ultra", "ultra_20x"}
                )
            )
            cur_tier = normalize_benefit_tier(current.tier if current else None)
            if not current or cur_tier.lower() not in allowed_tiers:
                logger.info(
                    "模型 %s 要求 %s 订阅，当前账号 %s (%s)，切换至对应等级账号",
                    model,
                    req_tier,
                    current.id if current else "none",
                    cur_tier,
                )
                switched, switched_ctx = await _try_switch_account_with_context(
                    model=model,
                    allow_ultra_spill=allow_ultra_spill,
                    required_tiers=tuple(req_tiers)
                    if req_tiers
                    else tuple(allowed_tiers),
                )
                if not switched:
                    cooldown = _cooldown_rate_limit_exception(
                        model, allowed_tiers=allowed_tiers, req_tier=req_tier
                    )
                    if cooldown is not None:
                        logger.warning("切换订阅账号失败: %s", cooldown.detail["message"])
                        raise cooldown
                    list_accounts = getattr(account_svc, "list_accounts", None)
                    if list_accounts is None or any(
                        normalize_benefit_tier(a.tier).lower() in allowed_tiers
                        for a in list_accounts()
                    ):
                        raise HTTPException(503, detail="订阅账号探活或认证刷新暂不可用，请稍后重试。")
                    logger.warning(
                        "模型 %s 要求 %s 订阅，当前无可用对应等级账号",
                        model,
                        req_tier,
                    )
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "message": f"模型 '{model}' 需要 Google AI Studio {req_tier} 订阅，当前账号池中无就绪的付费账号。",
                            "type": "permission_denied",
                        },
                    )
                return switched_ctx or await _resolve_active_session_context()

    if (
        current is not None
        and rotator is not None
        and model
        and attempt == 0
        and (allow_ultra_spill or _rotator_strategy() in (
            "quota_balanced",
            "balanced",
            "least_used",
            "round_robin",
            "round-robin",
            "rr",
            "per_model_round_robin",
        ))
    ):
        # 动态按模型选号（额度均衡 / 最少使用 / 分模型轮换）：取号、绑定与独立快照均在切号锁内原子完成
        async with _get_switch_lock():
            check_region_emergency()
            latest = account_svc.get_active_account() if account_svc else None
            best = await rotator.get_next_account(
                model=model,
                current_account_id=latest.id if latest else current.id,
                required_tiers=tuple(allowed_tiers) if allowed_tiers else None,
                allow_ultra_spill=allow_ultra_spill,
            )
            if best is not None:
                ctx = await _bind_selection(best.id, getattr(best, "spill_lease_id", None))
                if ctx is not None:
                    return ctx

    if current is not None and rotator is not None:
        async with _get_switch_lock():
            check_region_emergency()
            from aistudio_api.infrastructure.account.cookie_parser import (
                normalize_benefit_tier,
            )

            # 等锁期间目标可能变化，在锁内校验最新目标并原子克隆独立 SessionContext，绝不在锁外裸读共享会话。
            current = account_svc.get_active_account() if account_svc else None
            if (
                current is not None
                and (
                    not allowed_tiers
                    or normalize_benefit_tier(current.tier).lower() in allowed_tiers
                )
                and ("carbon" in (model or "").lower() or not is_ultra_account(tier=current.tier))
                and rotator.is_account_available(current.id, model=model)
            ):
                if _is_session_bound_to_account(current.id):
                    return _clone_active_session_context() or await _resolve_active_session_context()
                logger.info(
                    "同步注册表与实际会话: account=%s, 尝试=%d",
                    current.id,
                    attempt + 1,
                )
                if await _ensure_bound_account(current.id):
                    return _clone_active_session_context() or await _resolve_active_session_context()
                # 当前账号凭据损坏时退出锁，继续尝试健康备用账号。

    switched_ok, switched_ctx = await _try_switch_account_with_context(
        model=model,
        failed_account_id=current.id if current else None,
        allow_ultra_spill=allow_ultra_spill,
    )
    if not switched_ok:
        if not getattr(rotator, "region_emergency_stop", False):
            cooldown = _cooldown_rate_limit_exception(
                model, allowed_tiers=allowed_tiers, req_tier=req_tier
            )
            if cooldown is not None:
                logger.warning("无可用账号: %s", cooldown.detail["message"])
                raise cooldown
        raise HTTPException(503, detail="No available accounts for this request.")
    return switched_ctx or await _resolve_active_session_context()


def record_rotator_event(
    event: str,
    model: str | None = None,
    usage: dict[str, object] | None = None,
    account_id: str | None = None,
    message: str | None = None,
    attempt_pt_date: str | None = None,
    update_health: bool = True,
) -> None:
    """记录指定账号的事件。部分生成时用 message 区分异常中断和主动取消。"""
    rotator = runtime_state.rotator
    if not rotator:
        return
    account_service = runtime_state.account_service
    if account_id is not None:
        if not account_id or (
            account_service is not None
            and account_service.get_account(account_id) is None
        ):
            return
        target_account_id = account_id
    else:
        account = account_service.get_active_account() if account_service else None
        if account is None:
            return
        target_account_id = account.id
    if event == "success":
        rotator.record_success(
            target_account_id,
            model=model,
            usage=usage,
            attempt_pt_date=attempt_pt_date,
            update_health=update_health,
        )
    elif event == "partial_usage":
        rotator.record_partial_usage(
            target_account_id,
            model=model,
            usage=usage,
            attempt_pt_date=attempt_pt_date,
            had_error=bool(message),
        )
    elif event == "rate_limited":
        if message is not None:
            rotator.record_rate_limited(target_account_id, model=model, message=message)
        else:
            rotator.record_rate_limited(target_account_id, model=model)
    elif event == "auth_error":
        rotator.record_auth_error(target_account_id, model=model)
    elif event == "error":
        rotator.record_error(target_account_id, model=model)


async def purge_unusable_account(
    account_id: str,
    *,
    reason: str = "session_expired",
    expected_cookie_id: str | None = None,
    account_service: object | None = None,
    rotator: object | None = None,
    client: object | None = None,
) -> bool:
    """兼容旧调用方；账号仅允许通过显式删除操作移除。"""
    return False


__all__ = [
    "MAX_RETRIES",
    "PER_ACCOUNT_CONCURRENCY",
    "acquire_account_generation_slot",
    "ensure_active_account",
    "notify_capacity_change",
    "purge_unusable_account",
    "record_rotator_event",
    "try_switch_account",
]
