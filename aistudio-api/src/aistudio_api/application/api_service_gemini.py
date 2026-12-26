"""Gemini-compatible application service handlers."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from asyncio import get_running_loop, timeout, timeout_at
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from anyio import CancelScope
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from aistudio_api.api.response_models import (
    GeminiCandidateResponse,
    GeminiContentResponse,
    GeminiCountTokensResponse,
    GeminiCreateDecisionResponse,
    GeminiDecisionModalityUsage,
    GeminiDecisionUsageResponse,
    GeminiGenerateContentResponse,
)
from aistudio_api.api.responses import to_gemini_parts, to_gemini_usage_metadata
from aistudio_api.api.schemas import (
    GeminiCountTokensRequest,
    GeminiCreateDecisionRequest,
    GeminiGenerateContentRequest,
)
from aistudio_api.api.state import runtime_state
from aistudio_api.application.account_orchestrator import (
    MAX_RETRIES,
    acquire_account_generation_slot,
    check_region_emergency,
    ensure_active_account,
    record_rotator_event,
    try_switch_account,
)
from aistudio_api.application.account_rotator import (
    get_pacific_date_key,
    is_daily_quota_message,
    parse_quota_reset_seconds,
)
from aistudio_api.application.chat_service import (
    NormalizedGeminiRequest,
    normalize_gemini_request,
)
from aistudio_api.application.token_estimator import (
    estimate_normalized_input_tokens,
    merge_or_estimate_usage,
)
from aistudio_api.domain.errors import (
    AccountRestrictedError,
    AccountVerificationRequiredError,
    AistudioError,
    AuthError,
    ModelLockedError,
    RequestError,
    SessionExpiredError,
    StaleSessionError,
    TransportError,
    UltraBusyYieldToProError,
    UsageLimitExceeded,
    is_account_verification_required_payload,
    is_model_unlocked_error_payload,
    is_region_restricted_payload,
    is_transient_rpc_error,
    is_transport_error,
    parse_upstream_grpc_error,
)
from aistudio_api.infrastructure.account.account_store import AccountMeta
from aistudio_api.infrastructure.gateway.client import (
    AIStudioClient,
    PreparedRequest,
)
from aistudio_api.infrastructure.gateway.session import SessionContext
from aistudio_api.infrastructure.gateway.wire_parser import merge_usage_snapshots
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("api.gemini")


def _request_context_snapshot(client: AIStudioClient) -> SessionContext:
    """在签名前绑定本次账号，未知来源用空上下文阻止回退到新活跃账号。"""
    session = getattr(client, "session", None)
    context = getattr(session, "active_context", None) if session is not None else None
    return context if isinstance(context, SessionContext) else SessionContext()


def _request_account(
    request_ctx: SessionContext | None,
) -> tuple[AccountMeta | None, str | None]:
    """按本次请求凭据定位账号，显式未知来源不能落到新的全局账号。"""
    account_svc = runtime_state.account_service
    if account_svc is None:
        return None, None
    if request_ctx is not None:
        account_id = (Path(request_ctx.auth_file).parent.name
                      if request_ctx.auth_file else request_ctx.account_id)
        if not account_id:
            return None, None
        return account_svc.get_account(account_id), account_id
    account = account_svc.get_active_account()
    return account, account.id if account else None


def _bind_request_account_log(request_ctx: SessionContext | None) -> None:
    """将当前请求实际绑定的账号写入协程上下文槽，供请求日志准确归因。"""
    from aistudio_api.application import request_log

    acc, acc_id = _request_account(request_ctx)
    if acc is not None or acc_id is not None:
        request_log.set_request_account(
            acc_id,
            getattr(acc, "email", None) if acc is not None else None,
            getattr(acc, "tier", None) if acc is not None else (
                request_ctx.tier if request_ctx is not None else None
            ),
        )


def _is_request_generation_current(request_ctx: SessionContext | None) -> bool:
    """认证结果只能影响生成该请求时使用的 Cookie 代际。"""
    account_svc = runtime_state.account_service
    if request_ctx is None or account_svc is None or not (request_ctx.auth_file or request_ctx.account_id):
        return True
    return bool(
        account_svc.is_cookie_generation_current(
            Path(request_ctx.auth_file).parent.name if request_ctx.auth_file else request_ctx.account_id,
            request_ctx.cookie_id,
        )
    )


def _record_request_rotator_event(
    event: Literal["auth_error", "rate_limited", "error", "success", "partial_usage"],
    *,
    model: str,
    request_ctx: SessionContext | None,
    usage: dict[str, object] | None = None,
    message: str | None = None,
    attempt_pt_date: str | None = None,
) -> None:
    """Usage belongs to the executing account, health only to current credentials."""
    account, account_id = _request_account(request_ctx)
    if request_ctx is not None and (account is None or not account_id):
        return
    current = _is_request_generation_current(request_ctx)
    if event not in ("success", "partial_usage") and not current:
        return
    record_rotator_event(
        event, model=model, usage=usage, account_id=account_id if request_ctx else None, message=message,
        attempt_pt_date=attempt_pt_date, update_health=current,
    )


def _is_prepared_binding_current(prepared: PreparedRequest) -> bool:
    """重放缓存签名时核对请求自身绑定账号的启用状态、代际、登录索引与订阅权益（不受其他并发请求切换全局活跃号干扰）。"""
    account_svc = runtime_state.account_service
    if account_svc is None:
        return True
    ctx = prepared.ctx
    if ctx is None or not ctx.auth_file:
        return False
    acc_id = Path(ctx.auth_file).parent.name
    account = account_svc.get_account(acc_id)
    if (
        account is None
        or not account.enabled
        or not _is_request_generation_current(ctx)
        or ctx.auth_user != account.auth_user
    ):
        return False
    from aistudio_api.infrastructure.account.cookie_parser import normalize_benefit_tier

    return normalize_benefit_tier(ctx.tier) == normalize_benefit_tier(account.tier)


async def _prepare_content_request(
    client: AIStudioClient,
    normalized: NormalizedGeminiRequest,
    prepared: PreparedRequest | None,
    *,
    force_recreate_signer: bool = False,
    ctx: SessionContext | None = None,
) -> PreparedRequest:
    """显式持有本次签名快照，普通与流式请求共用相同的上下文绑定。"""
    if prepared is not None and not force_recreate_signer:
        if _is_prepared_binding_current(prepared):
            # Reuse the signed payload, never a previous attempt's dispatch flags.
            return replace(prepared)
        logger.info("缓存签名的账户绑定已变化，重新准备请求")
    if isinstance(ctx, SessionContext):
        return await client.prepare_request(
            model=normalized.model,
            contents=normalized.contents,
            system_instruction_content=normalized.system_instruction,
            tools=normalized.tools,
            tool_config=normalized.tool_config,
            safety_settings=normalized.safety_settings,
            temperature=normalized.temperature,
            top_p=normalized.top_p,
            top_k=normalized.top_k,
            max_tokens=normalized.max_tokens,
            generation_config_overrides=normalized.generation_config_overrides,
            force_recreate_signer=force_recreate_signer,
            ctx=ctx,
        )
    return await client.prepare_request(
        model=normalized.model,
        contents=normalized.contents,
        system_instruction_content=normalized.system_instruction,
        tools=normalized.tools,
        tool_config=normalized.tool_config,
        safety_settings=normalized.safety_settings,
        temperature=normalized.temperature,
        top_p=normalized.top_p,
        top_k=normalized.top_k,
        max_tokens=normalized.max_tokens,
        generation_config_overrides=normalized.generation_config_overrides,
        force_recreate_signer=force_recreate_signer,
    )


AUTH_403_MAX_RETRIES = 1


def _check_region_error(exc: Exception) -> None:
    if is_region_restricted_payload(str(exc)):
        if runtime_state.rotator is not None:
            runtime_state.rotator.trigger_region_emergency_stop(str(exc))
        raise HTTPException(403, detail={
            "message": str(exc), "type": "region_blocked", "region_emergency_stop": True,
        }) from exc
    check_region_emergency()


class Auth403RetryManager:
    """Discard a rejected proof. Rebuild once, then isolate the failed generation."""

    def __init__(self, max_retries: int = AUTH_403_MAX_RETRIES) -> None:
        self.count: int = 0
        self.max_retries: int = max_retries
        self.current_prepared: PreparedRequest | None = None
        self.pinned_ctx: SessionContext | None = None
        self.force_recreate_signer: bool = False

    def retry_context(self, model: str) -> SessionContext | None:
        """A queued retry must still be eligible after other requests finish."""
        ctx = self.pinned_ctx
        if ctx is None or runtime_state.account_service is None:
            return ctx
        account, account_id = _request_account(ctx)
        if (not account or not account.enabled or not _is_request_generation_current(ctx)
                or account.auth_user != ctx.auth_user or account.tier != ctx.tier):
            return None
        rotator = runtime_state.rotator
        if account_id and rotator and not rotator.is_account_available(account_id, model):
            return None
        return ctx

    async def handle_403(
        self,
        exc: Exception,
        *,
        model: str,
        client: AIStudioClient | None,  # noqa: ARG002 - retained for existing callers
        request_ctx: SessionContext | None = None,
        has_yielded_data: bool = False,
        generation: _GenerationAttempt | None = None,
    ) -> bool:
        if request_ctx is None and self.current_prepared is not None:
            request_ctx = self.current_prepared.ctx
        self.current_prepared = None
        self.pinned_ctx = None
        self.force_recreate_signer = False
        _check_region_error(exc)
        if (isinstance(exc, (AccountVerificationRequiredError, AccountRestrictedError))
                or is_account_verification_required_payload(str(exc))):
            return await handle_attempt_exception(
                exc, attempt=0, model_path=model, normalized_model=model,
                request_ctx=request_ctx, has_yielded_data=has_yielded_data,
            )
        if isinstance(exc, ModelLockedError) or is_model_unlocked_error_payload(str(exc)):
            if not has_yielded_data and _is_request_generation_current(request_ctx):
                from aistudio_api.application.account_orchestrator import (
                    _try_switch_account_with_context,
                )
                from aistudio_api.infrastructure.account.cookie_parser import (
                    normalize_benefit_tier,
                )
                from aistudio_api.infrastructure.gateway.model_discovery import (
                    model_discovery,
                )

                account, failed_id = _request_account(request_ctx)
                failed_id = failed_id or getattr(request_ctx, "account_id", "")
                tier = normalize_benefit_tier(
                    getattr(request_ctx, "tier", None) or getattr(account, "tier", "Free")
                )
                levels = ("Free", "Plus", "Pro", "Ultra", "Ultra_20X")
                allowed = model_discovery.get_required_tiers(model)
                higher = tuple(
                    level for level in levels[levels.index(tier) + 1:]
                    if not allowed or level in allowed
                )
                if higher and failed_id:
                    switched, target = await _try_switch_account_with_context(
                        model=model,
                        failed_account_id=failed_id,
                        required_tiers=higher,
                        immediate=True,
                        expected_cookie_id=request_ctx.cookie_id if request_ctx else None,
                    )
                    if switched and target and normalize_benefit_tier(target.tier) in higher:
                        target_id = target.account_id or (
                            Path(target.auth_file).parent.name if target.auth_file else ""
                        )
                        if target_id and target_id != failed_id:
                            self.pinned_ctx = target
                            return True
            raise HTTPException(
                403, detail={"message": str(exc), "type": "model_locked"}
            ) from exc
        if not _is_request_generation_current(request_ctx):
            if not has_yielded_data:
                return True
            raise HTTPException(
                503, detail="Request credentials were replaced."
            ) from exc
        if has_yielded_data:
            return await _expire_and_switch(exc, model, request_ctx, True)

        if self.count == 0 and self.max_retries > 0:
            if generation is None or not generation.usage_accounted:
                _record_request_rotator_event("auth_error", model=model, request_ctx=request_ctx)
            self.count = 1
            self.pinned_ctx = request_ctx
            self.force_recreate_signer = True
            return True
        return await _expire_and_switch(exc, model, request_ctx, has_yielded_data, generation)


async def _expire_and_switch(
    exc: Exception, model: str, ctx: SessionContext | None, has_yielded_data: bool,
    generation: _GenerationAttempt | None = None,
) -> bool:
    _, failed_id = _request_account(ctx)
    if not _is_request_generation_current(ctx):
        if not has_yielded_data:
            return True
        raise HTTPException(503, detail="Request credentials were replaced.") from exc
    if failed_id:
        switched = await try_switch_account(
            model=model, failed_account_id=failed_id, is_session_expired=True,
            expected_cookie_id=ctx.cookie_id if ctx else None,
        )
        if generation is not None and generation.rpc_dispatched:
            generation.mark_accounted()  # record_session_expired counted this RPC.
        if switched and not has_yielded_data and _retry_limit() > 1:
            return True
    status = 401 if isinstance(exc, SessionExpiredError) else 403
    message = classify_gemini_error_payload(exc)[1]
    raise HTTPException(status, detail={"message": message, "type": "auth_error"}) from exc


WIRE_TO_GEMINI_FINISH_REASON: dict[int, str] = {
    0: "FINISH_REASON_UNSPECIFIED",
    1: "STOP",
    2: "MAX_TOKENS",
    3: "SAFETY",
    4: "RECITATION",
    5: "OTHER",
    6: "LANGUAGE",
    7: "BLOCKLIST",
    8: "PROHIBITED_CONTENT",
    9: "SPII",
    10: "MALFORMED_FUNCTION_CALL",
    11: "IMAGE_SAFETY",
    12: "UNEXPECTED_TOOL_CALL",
    13: "TOO_MANY_TOOL_CALLS",
    14: "IMAGE_PROHIBITED_CONTENT",
    15: "IMAGE_OTHER",
    16: "NO_IMAGE",
    17: "IMAGE_RECITATION",
    18: "MISSING_THOUGHT_SIGNATURE",
}


def to_gemini_finish_reason(wire_code: int | str | None) -> str:
    if wire_code is None:
        return "STOP"
    if isinstance(wire_code, str):
        clean = wire_code.strip().upper()
        if not clean:
            return "STOP"
        if clean.isdigit():
            code_num = int(clean)
            if code_num == 22:
                return "STOP"
            return WIRE_TO_GEMINI_FINISH_REASON.get(
                code_num, "FINISH_REASON_UNSPECIFIED"
            )
        return clean
    if wire_code == 22:
        return "STOP"
    return WIRE_TO_GEMINI_FINISH_REASON.get(wire_code, "FINISH_REASON_UNSPECIFIED")


def clean_upstream_error_message(raw_msg: str) -> str:
    """Extract a clean, readable error message from Google/JSPB upstream error strings."""
    if not raw_msg:
        return ""
    text = raw_msg.strip()
    # 若不包含 JSPB/batchexecute 特征结构，直接保留原始错误文本
    if "[,[" not in text and "[null,[" not in text and not text.startswith("[,"):
        return text
    inner = text
    while True:
        m = re.match(r"^HTTP\s+\d+:\s*(.*)$", inner)
        if m:
            inner = m.group(1).strip()
        else:
            break
    _, msg = parse_upstream_grpc_error(inner)
    return msg or inner


def active_account_cooldown_remaining(account_id: str | None, model: str) -> float:
    """查询账号在目标模型上的剩余冷却秒数，用于区分瞬时 RPM 限流与日配额耗尽。"""
    if not account_id:
        return 0.0
    rotator = runtime_state.rotator
    if rotator is None:
        return 0.0
    try:
        stats = rotator.get_account_stats(account_id)
        if stats is None:
            return 0.0
        return float(stats.get_cooldown_remaining(model))
    except Exception:
        return 0.0


def classify_gemini_error_payload(exc: Exception) -> tuple[int, str, str]:
    """Extract standard Gemini HTTP status code, message, and status string from an exception."""
    if isinstance(exc, SessionExpiredError):
        return (
            401,
            "All accounts have expired sessions. Please import fresh cookies.",
            "UNAUTHENTICATED",
        )
    if isinstance(exc, AuthError):
        return 403, str(exc), "PERMISSION_DENIED"
    if isinstance(exc, UsageLimitExceeded):
        return 429, str(exc), "RESOURCE_EXHAUSTED"
    if isinstance(exc, (ValueError, RequestValidationError)):
        return 400, str(exc), "INVALID_ARGUMENT"
    if isinstance(exc, HTTPException):
        status = exc.status_code
        detail = exc.detail
        raw_msg = detail.get("message") if isinstance(detail, dict) else detail
        msg = str(raw_msg) if raw_msg is not None else ""
        clean_msg = clean_upstream_error_message(msg)
        status_map = {
            400: "INVALID_ARGUMENT",
            401: "UNAUTHENTICATED",
            403: "PERMISSION_DENIED",
            404: "NOT_FOUND",
            429: "RESOURCE_EXHAUSTED",
            500: "INTERNAL",
            502: "UNAVAILABLE",
            503: "UNAVAILABLE",
            504: "DEADLINE_EXCEEDED",
        }
        return (
            status,
            clean_msg,
            status_map.get(status, "INTERNAL" if status >= 500 else "UNKNOWN"),
        )
    if isinstance(exc, RequestError):
        status = exc.status if exc.status > 0 else 500
        clean_msg = clean_upstream_error_message(str(exc))
        status_map = {
            400: "INVALID_ARGUMENT",
            401: "UNAUTHENTICATED",
            403: "PERMISSION_DENIED",
            404: "NOT_FOUND",
            429: "RESOURCE_EXHAUSTED",
            500: "INTERNAL",
            502: "UNAVAILABLE",
            503: "UNAVAILABLE",
            504: "DEADLINE_EXCEEDED",
        }
        return (
            status,
            clean_msg,
            status_map.get(status, "INTERNAL" if status >= 500 else "UNKNOWN"),
        )
    if isinstance(exc, TransportError):
        return 502, str(exc), "UNAVAILABLE"
    if isinstance(exc, AistudioError):
        return 500, str(exc), "INTERNAL"
    return 500, str(exc), "INTERNAL"


def _retry_limit() -> int:
    from aistudio_api.application import account_orchestrator
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_pool_capacity_settings,
    )

    if MAX_RETRIES != 3:
        return MAX_RETRIES
    if account_orchestrator.MAX_RETRIES != 3 or os.getenv("AISTUDIO_MAX_RETRIES"):
        return account_orchestrator.MAX_RETRIES
    return max(1, int(get_pool_capacity_settings()["switch_max_retries"]))


def _max_quota_switches() -> int:
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_pool_capacity_settings,
    )

    quota_cap = int(get_pool_capacity_settings()["quota_exhausted_switch_limit"])
    if quota_cap > 0:
        return quota_cap
    account_svc = runtime_state.account_service
    if account_svc is not None and hasattr(account_svc, "list_accounts"):
        try:
            return max(4, len(account_svc.list_accounts()))
        except Exception:
            pass
    return 8


async def handle_attempt_exception(
    exc: Exception,
    *,
    attempt: int,
    model_path: str,
    normalized_model: str | None,
    request_ctx: SessionContext | None = None,
    has_yielded_data: bool = False,
    quota_switches: int = 0,
    auth_manager: Auth403RetryManager | None = None,
    generation: _GenerationAttempt | None = None,
) -> bool:
    """Handle per-attempt error classification and account switching.

    Returns True if the operation should be retried, or raises HTTPException / re-raises.
    """
    retry_limit = _retry_limit()
    if has_yielded_data:
        if isinstance(exc, HTTPException):
            raise exc
        code, msg, _ = classify_gemini_error_payload(exc)
        raise HTTPException(code, detail=msg) from exc
    _check_region_error(exc)
    target_model = normalized_model or model_path
    if isinstance(exc, HTTPException):
        raise exc
    if is_account_verification_required_payload(str(exc)):
        exc = AccountVerificationRequiredError(str(exc))
    elif isinstance(exc, ModelLockedError) or (
        not isinstance(exc, (AccountVerificationRequiredError, AccountRestrictedError))
        and is_model_unlocked_error_payload(str(exc))
    ):
        return await Auth403RetryManager().handle_403(
            exc, model=target_model, client=runtime_state.client, request_ctx=request_ctx,
            has_yielded_data=has_yielded_data,
        )
    elif isinstance(exc, RequestError):
        if exc.status == 429:
            exc = UsageLimitExceeded(str(exc))
        elif exc.status == 401:
            exc = SessionExpiredError(str(exc))
        elif exc.status == 403:
            exc = AuthError(str(exc))
    if isinstance(exc, StaleSessionError):
        if not has_yielded_data:
            logger.info("请求凭据代际已更新，重新准备请求: model=%s", target_model)
            return True
        raise HTTPException(503, detail="Request credentials were replaced.") from exc
    account_svc = runtime_state.account_service
    active_acc, failed_id = _request_account(request_ctx)

    def retry_after_refresh() -> bool:
        # A successful credential refresh bypasses record_session_expired.
        if generation is not None:
            generation.record_error()
        return True

    if isinstance(exc, AuthError) and not _is_request_generation_current(request_ctx):
        if not has_yielded_data:
            logger.info("忽略旧 Cookie 代际的认证结果: account=%s", failed_id)
            return retry_after_refresh()
        raise HTTPException(503, detail="Request credentials were replaced.") from exc

    if isinstance(exc, ValueError):
        raise HTTPException(
            400, detail={"message": str(exc), "type": "bad_request"}
        ) from exc

    if isinstance(exc, AuthError) and not isinstance(
        exc, (AccountVerificationRequiredError, AccountRestrictedError)
    ):
        if (attempt == 0 and not has_yielded_data and account_svc is not None
                and active_acc is not None and (auth_manager is None or not auth_manager.count)):
            if auth_manager is not None:
                auth_manager.count = 1
            # 遇到 401 时仅首轮尝试一次滚动 Cookie 续期；必须真正拿到新 PSIDTS 且通过 MakerSuite RPC 校验才原地重试（避免被死会话返回的 SIDCC 欺骗循环空转）
            try:
                from aistudio_api.infrastructure.account.cookie_parser import (
                    load_cookies_from_auth_file,
                    verify_makersuite_auth,
                )

                auth_path = account_svc.get_account_auth_path(active_acc.id)
                cdict = load_cookies_from_auth_file(auth_path) if auth_path else {}
                before_ts = cdict.get("__Secure-1PSIDTS", "")
                before_3ts = cdict.get("__Secure-3PSIDTS", "")
                if cdict and hasattr(account_svc, "rotate_account_cookies"):
                    session = (
                        runtime_state.client.session
                        if runtime_state.client
                        else None
                    )
                    rot_res = await account_svc.rotate_account_cookies(
                        active_acc.id, session
                    )
                    if rot_res.get(
                        "stale"
                    ) is True or not _is_request_generation_current(request_ctx):
                        return retry_after_refresh()
                    new_cookies = rot_res.get("cookies")
                    after_ts = (
                        new_cookies.get("__Secure-1PSIDTS", "")
                        if isinstance(new_cookies, dict)
                        else ""
                    )
                    after_3ts = (
                        new_cookies.get("__Secure-3PSIDTS", "")
                        if isinstance(new_cookies, dict)
                        else ""
                    )
                    updated_set = set(rot_res.get("updated") or [])
                    psidts_rotated = bool(
                        (after_ts and after_ts != before_ts)
                        or (after_3ts and after_3ts != before_3ts)
                        or ({"__Secure-1PSIDTS", "__Secure-3PSIDTS"} & updated_set)
                    )
                    if rot_res.get("ok") and psidts_rotated:
                        check_cookies = new_cookies if isinstance(new_cookies, dict) else cdict
                        alive, code, _ = await verify_makersuite_auth(
                            check_cookies,
                            auth_user=active_acc.auth_user or "0",
                        )
                        if alive and code == 200 and retry_limit > 1:
                            logger.info(
                                "账号 %s 触发 401 后完成 PSIDTS 轮换并通过校验，原地重试",
                                active_acc.id,
                            )
                            return retry_after_refresh()
            except Exception as rot_err:
                logger.debug("401 Cookie 轮换探测异常: %s", rot_err)

            # Rotation can fail even though a concurrent refresh left valid credentials on disk.
            try:
                verify_path = account_svc.get_account_auth_path(active_acc.id)
                fresh_disk_cookies = (
                    load_cookies_from_auth_file(verify_path)
                    if verify_path and Path(verify_path).is_file() else {}
                )
                if fresh_disk_cookies:
                    still_alive, _, _ = await verify_makersuite_auth(
                        fresh_disk_cookies, auth_user=active_acc.auth_user or "0"
                    )
                    if still_alive:
                        if not _is_request_generation_current(request_ctx):
                            return retry_after_refresh()
                        session = getattr(runtime_state.client, "session", None)
                        if session is not None:
                            try:
                                await session.transition_to_account(str(verify_path), force_refresh=True)
                            except Exception:
                                logger.debug("Could not reload verified session", exc_info=True)
                        return retry_after_refresh()
            except Exception:
                logger.debug("401 disk credential verification failed", exc_info=True)

        return await _expire_and_switch(exc, target_model, request_ctx, has_yielded_data, generation)

    if isinstance(exc, (AccountVerificationRequiredError, AccountRestrictedError)):
        rotator = runtime_state.rotator
        verification = isinstance(exc, AccountVerificationRequiredError)
        if failed_id and rotator is not None:
            if verification:
                rotator.record_verification_required(failed_id, reason=str(exc))
            else:
                rotator.record_restricted(failed_id, reason=str(exc))
        if failed_id and not has_yielded_data and await try_switch_account(
            model=target_model, failed_account_id=failed_id, immediate=True,
            expected_cookie_id=request_ctx.cookie_id if request_ctx else None,
        ):
            return True
        raise HTTPException(403, detail={
            "message": str(exc),
            "type": "verification_required" if verification else "restricted",
        }) from exc

    if isinstance(exc, RequestError) and exc.status == 503:
        if not has_yielded_data and attempt < retry_limit - 1:
            if await try_switch_account(model=target_model, failed_account_id=failed_id, immediate=True):
                return True
            rotator = runtime_state.rotator
            account_usable = True
            if rotator is not None and failed_id:
                account_usable = rotator.is_account_available(failed_id, model=target_model)
            if account_usable and attempt == 0:
                delay = random.uniform(1.5, 2.0)
                logger.warning(
                    "503 服务暂不可用且无其他可用账号切换，执行原地退避重试 (%d/%d): model=%s, account=%s, delay=%.2fs",
                    attempt + 1, 1, target_model, failed_id, delay,
                )
                await asyncio.sleep(delay)
                return True
        raise HTTPException(503, detail={"message": str(exc), "type": "unavailable"}) from exc

    if isinstance(exc, UsageLimitExceeded):
        runtime_state.record(target_model, "rate_limited")
        upstream_detail = clean_upstream_error_message(str(exc))
        # 把 Google 原文传下去，让 rotator 解析「resets in 11 hours」并据此冷却
        if generation is None or not generation.usage_accounted:
            if generation is not None:
                generation.mark_accounted()
            _record_request_rotator_event(
                "rate_limited",
                model=target_model,
                request_ctx=request_ctx,
                message=exc.quota_detail,
            )
        logger.warning(
            "账号触发 429 限流: model=%s, detail=%s", target_model, upstream_detail
        )
        max_q_switches = _max_quota_switches()
        if (
            retry_limit > 1
            and quota_switches < max_q_switches
            and not has_yielded_data
            and await try_switch_account(
                model=target_model, failed_account_id=failed_id, immediate=True
            )
        ):
            logger.warning(
                "触发 429 限流，切换账号重试 (%d/%d): model=%s",
                quota_switches + 1,
                max_q_switches,
                target_model,
            )
            return True
        cooldown_remaining = active_account_cooldown_remaining(failed_id, target_model)
        is_daily_quota = (
            is_daily_quota_message(exc.quota_detail)
            or parse_quota_reset_seconds(exc.quota_detail) is not None
        )
        if is_daily_quota:
            message = (
                f"All accounts reached daily quota for model '{target_model}'. "
                f"{upstream_detail}"
            )
        else:
            retry_hint = (
                f"retry after ~{int(cooldown_remaining)}s"
                if cooldown_remaining > 0
                else "retry shortly"
            )
            message = (
                f"Rate limit exceeded (HTTP 429, {retry_hint}): "
                f"{upstream_detail or 'upstream quota exhausted'}"
            )
        logger.warning(
            "模型 %s 所有账号均在冷却中 (cooldown_remaining=%ds, daily_quota=%s)",
            target_model,
            int(cooldown_remaining),
            is_daily_quota,
        )
        raise HTTPException(
            429,
            detail={"message": message, "type": "rate_limit_exceeded"},
        ) from exc

    if (
        isinstance(exc, RequestError)
        and exc.status == 204
        and attempt < retry_limit - 1
        and not has_yielded_data
    ):
        logger.warning("收到上游 204 空响应，立即重试")
        return True

    # 针对 Google 上游偶发且完全随机的 RPC 路由 404 (Ambiguous request for service '' and method '/GenerativeService.*')：
    # 此报错为上游端点偶发抖动，在未产生输出时当场立即重试（严禁切号以防浪费配额，其他 404 严格按原样报错抛出）
    if (
        is_transient_rpc_error(exc)
        and not has_yielded_data
        and attempt < retry_limit - 1
    ):
        logger.warning(
            "上游 404 路由抖动，立即重试 (%d/%d): %s",
            attempt + 1,
            retry_limit,
            clean_upstream_error_message(str(exc)),
        )
        return True

    def record_failure() -> None:
        runtime_state.record(target_model, "errors")
        if generation is None or not generation.usage_accounted:
            if generation is not None:
                generation.mark_accounted()
            _record_request_rotator_event("error", model=target_model, request_ctx=request_ctx)

    if is_transport_error(exc):
        # 传输失败只能使用普通预算，最后一次失败或已发出内容时不再切号。
        if not has_yielded_data and attempt < retry_limit - 1:
            logger.warning(
                "传输或签名异常，切换账号重试 (%d/%d): %s",
                attempt + 1,
                retry_limit,
                exc,
            )
            if await try_switch_account(
                model=target_model, failed_account_id=failed_id
            ):
                logger.info("已切换账号重试 (%d/%d)", attempt + 1, retry_limit)
                return True
        record_failure()
        logger.warning("上游传输中断 (502): %s", exc)
        raise HTTPException(
            502, detail={"message": str(exc), "type": "upstream_error"}
        ) from exc
    if isinstance(exc, RequestError):
        clean_msg = clean_upstream_error_message(str(exc))
        status_code = exc.status if exc.status > 0 else 500
        error_type = (
            "bad_request"
            if status_code == 400
            else "not_found"
            if status_code == 404
            else "upstream_error"
        )
        logger.warning(
            "上游返回请求错误: status=%d, message=%s", status_code, clean_msg
        )
        raise HTTPException(
            status_code, detail={"message": clean_msg, "type": error_type}
        ) from exc

    if isinstance(exc, AistudioError):
        record_failure()
        logger.warning("服务端处理异常: %s", exc)
        raise HTTPException(
            500, detail={"message": str(exc), "type": "server_error"}
        ) from exc

    record_failure()
    logger.error("请求处理发生未捕获异常: %s", exc)
    logger.debug("异常堆栈详情:", exc_info=True)
    raise HTTPException(
        500, detail={"message": str(exc), "type": "server_error"}
    ) from exc


@dataclass
class _GenerationAttempt:
    model: str
    est_input: int
    ctx: SessionContext | None = None
    pt_date: str = ""
    usage: dict | None = None
    visible: list[str] = field(default_factory=list)
    thinking: list[str] = field(default_factory=list)
    tools: list = field(default_factory=list)
    media_count: int = 0
    prepared: PreparedRequest | None = None
    usage_accounted: bool = False

    @property
    def rpc_dispatched(self) -> bool:
        return self.prepared is not None and self.prepared.rpc_dispatched is True

    @property
    def has_meaningful_generation(self) -> bool:
        return bool(self.visible or self.thinking or self.tools or self.media_count)

    def observe(self, kind: str, value: object) -> None:
        if kind == "usage" and isinstance(value, dict):
            self.usage = merge_usage_snapshots(self.usage, value)
        elif kind in ("body", "thinking", "code_output") and isinstance(value, str) and value.strip():
            (self.thinking if kind == "thinking" else self.visible).append(value)
        elif kind == "tool_calls" and isinstance(value, list):
            self.tools.extend(call for call in value if call)
        elif kind in ("images", "reasoning_images") and isinstance(value, list):
            self.media_count += len(value)
        if self.prepared is not None:
            self.prepared.has_meaningful_generation = self.has_meaningful_generation

    def mark_accounted(self) -> None:
        self.usage_accounted = True
        if self.prepared is not None:
            self.prepared.usage_accounted = True

    def settle(self, *, partial: bool = False, had_error: bool = False) -> dict:
        if not self.usage_accounted:
            self.usage = merge_or_estimate_usage(
                self.usage, est_input=self.est_input, visible_text="".join(self.visible),
                thinking_text="".join(self.thinking), tool_calls=self.tools,
                media_count=self.media_count,
            )
            if partial and not self.usage["prompt_tokens"] and not self.usage["upstream_total_tokens"]:
                self.usage["prompt_tokens"] = max(0, self.est_input)
                self.usage["total_tokens"] = max(
                    1, self.usage["prompt_tokens"] + self.usage["completion_tokens"],
                )
            self.mark_accounted()
            _record_request_rotator_event(
                "partial_usage" if partial else "success", model=self.model,
                request_ctx=self.ctx, usage=self.usage, attempt_pt_date=self.pt_date,
                message="interrupted" if had_error else None,
            )
        return self.usage or {}

    def record_error(self) -> None:
        if not self.rpc_dispatched or self.usage_accounted:
            return
        self.mark_accounted()
        _record_request_rotator_event("error", model=self.model, request_ctx=self.ctx)

    def _account_interruption(self, exc: BaseException, auth_manager: Auth403RetryManager) -> None:
        if self.usage_accounted or not (self.rpc_dispatched or self.has_meaningful_generation):
            return
        if self.has_meaningful_generation or isinstance(
            exc, (TimeoutError, asyncio.CancelledError, GeneratorExit, TransportError)
        ):
            self.settle(partial=True, had_error=isinstance(exc, Exception))
            return

        status = exc.status if isinstance(exc, RequestError) else getattr(exc, "status_code", None)
        if isinstance(exc, UsageLimitExceeded) or status == 429:
            self.mark_accounted()
            _record_request_rotator_event(
                "rate_limited", model=self.model, request_ctx=self.ctx,
                message=exc.quota_detail if isinstance(exc, UsageLimitExceeded) else str(exc),
            )
            return

        # Expiring a session already increments requests and errors in the rotator.
        expires_session = (
            (status in (401, 403) and isinstance(exc, RequestError))
            or isinstance(exc, SessionExpiredError)
            or (type(exc) is AuthError and auth_manager.count >= auth_manager.max_retries)
        )
        if expires_session and _request_account(self.ctx)[1]:
            return
        if isinstance(exc, (RequestError, HTTPException, AuthError)):
            self.record_error()

    @asynccontextmanager
    async def open(
        self, attempt: int, client: AIStudioClient, auth_manager: Auth403RetryManager,
        *, normalized: NormalizedGeminiRequest | None = None,
        decision: GeminiCreateDecisionRequest | None = None,
    ):
        """Bind, sign and reserve once. Yielding Ultra happens before an RPC is sent."""
        rotator = runtime_state.rotator
        ctx = auth_manager.retry_context(self.model)
        if ctx is None:
            ctx = await ensure_active_account(attempt, model=self.model, allow_ultra_spill=True)
        self.ctx = ctx if isinstance(ctx, SessionContext) else _request_context_snapshot(client)
        async with AsyncExitStack() as stack:
            for binding in range(2):
                request_ctx = self.ctx
                lease = request_ctx.spill_lease_id
                force = auth_manager.force_recreate_signer
                auth_manager.force_recreate_signer = False
                try:
                    if normalized is not None:
                        prepared = await _prepare_content_request(
                            client, normalized, auth_manager.current_prepared,
                            force_recreate_signer=force, ctx=request_ctx,
                        )
                    else:
                        assert decision is not None
                        prepared = await client.prepare_decision_request(
                            model=self.model, raw_input=decision.input,
                            questions={k: v.model_dump(mode="json", exclude_none=True)
                                       for k, v in decision.questions.items()},
                            temperature=decision.temperature, force_recreate_signer=force,
                            **({"ctx": request_ctx} if request_ctx.auth_file or request_ctx.account_id else {}),
                        )
                    self.ctx = prepared.ctx or request_ctx
                    self.prepared = prepared
                    _bind_request_account_log(self.ctx)
                    _, slot_acc_id = _request_account(self.ctx)
                    auth_manager.current_prepared = prepared
                    try:
                        await stack.enter_async_context(acquire_account_generation_slot(
                            slot_acc_id, model=self.model, spill_lease_id=self.ctx.spill_lease_id,
                        ))
                    except UltraBusyYieldToProError:
                        if binding or not slot_acc_id:
                            raise HTTPException(503, detail="No available Pro account.") from None
                        auth_manager.current_prepared = None
                        auth_manager.pinned_ctx = None
                        self.ctx = None
                    else:
                        lease = None  # confirmed by the slot
                        break
                finally:
                    if lease and rotator is not None:
                        rotator.cancel_ultra_spill(lease)
                self.ctx = await ensure_active_account(
                    attempt, model=self.model, excluded_ids={slot_acc_id}, allow_ultra_spill=False,
                )
                if self.ctx is None:
                    raise HTTPException(503, detail="No available Pro account.")

            self.pt_date = get_pacific_date_key()
            if slot_acc_id and rotator is not None:
                rotator.acquire_model_inflight(
                    slot_acc_id, self.model, attempt_pt_date=self.pt_date, est_tokens=self.est_input,
                )
                stack.callback(
                    rotator.release_model_inflight, slot_acc_id, self.model,
                    attempt_pt_date=self.pt_date, est_tokens=self.est_input,
                )
            try:
                yield prepared
            except BaseException as exc:
                try:
                    self._account_interruption(exc, auth_manager)
                except Exception:
                    logger.exception("上游请求记账失败: model=%s", self.model)
                raise
            finally:
                auth_manager.current_prepared = None


GENERATION_TIMEOUT_SEC = 180
STREAM_GENERATION_TIMEOUT_SEC = int(os.getenv("AISTUDIO_STREAM_TIMEOUT_SEC", "600"))


async def _do_generate_content(
    model_path: str,
    req: GeminiGenerateContentRequest,
    client: AIStudioClient,
    *, is_admin: bool = False,
) -> GeminiGenerateContentResponse:
    # Native Gemini and OpenAI share one deadline across all attempts.
    try:
        async with timeout(GENERATION_TIMEOUT_SEC):
            return await _generate_with_retries(model_path, req, client, is_admin=is_admin)
    except TimeoutError as exc:
        raise HTTPException(504, detail="Generation deadline exceeded") from exc


async def _generate_with_retries(
    model_path: str,
    req: GeminiGenerateContentRequest,
    client: AIStudioClient,
    *, is_admin: bool = False,
) -> GeminiGenerateContentResponse:
    last_error: Exception | None = None
    retry_limit = _retry_limit()
    quota_limit = _max_quota_switches()
    auth_manager = Auth403RetryManager()
    total_attempts = retry_limit + AUTH_403_MAX_RETRIES + quota_limit
    ordinary_attempt = 0
    quota_switches = 0

    for attempt in range(total_attempts):
        if ordinary_attempt >= retry_limit:
            break
        state = _GenerationAttempt(model_path, 0)
        normalized = None
        try:
            normalized = normalize_gemini_request(req, model_path, is_admin=is_admin)
            state = _GenerationAttempt(normalized.model, estimate_normalized_input_tokens(normalized))
            async with state.open(attempt, client, auth_manager, normalized=normalized) as prepared:
                output = await client.generate_content(model=normalized.model, prepared=prepared)
                state.observe("usage", output.usage)
                state.observe("body", output.text)
                state.observe("thinking", output.thinking)
                state.observe("code_output", getattr(output, "code_output", ""))
                state.observe("tool_calls", output.function_calls)
                state.observe("images", output.images)
                state.observe("reasoning_images", output.reasoning_images)
                usage = state.settle()
            final_fr = to_gemini_finish_reason(
                output.candidates[0].finish_reason if output.candidates else None
            )
            runtime_state.record(
                normalized.model,
                "success",
                usage=usage,
                finish_reason=final_fr,
            )
            pt = usage["prompt_tokens"]
            ct = usage["completion_tokens"]
            logger.info(
                "非流式完成: model=%s, finish=%s, in=%s, out=%s",
                normalized.model,
                final_fr,
                pt,
                ct,
            )
            cand = output.candidates[0] if output.candidates else None
            return GeminiGenerateContentResponse(
                candidates=[
                    GeminiCandidateResponse(
                        content=GeminiContentResponse(
                            parts=to_gemini_parts(
                                output.text,
                                function_calls=output.function_calls,
                                function_responses=output.function_responses,
                                thinking=output.thinking,
                                images=output.images,
                                reasoning_images=output.reasoning_images,
                                thinking_signature=cand.thinking_signature
                                if cand
                                else "",
                                text_signature=cand.text_signature if cand else "",
                                standalone_signature=(
                                    cand.standalone_signature if cand else ""
                                ),
                            ),
                        ),
                        finishReason=final_fr,
                        index=0,
                    )
                ],
                usageMetadata=to_gemini_usage_metadata(usage),
                modelVersion=normalized.model,
                responseId=output.response_id or None,
            )
        except Exception as exc:
            if state.has_meaningful_generation:
                raise
            request_ctx = state.ctx
            last_error = exc
            if isinstance(exc, AuthError) and not isinstance(
                exc,
                (
                    SessionExpiredError,
                    AccountVerificationRequiredError,
                    AccountRestrictedError,
                ),
            ):
                target_m = normalized.model if normalized else model_path
                if await auth_manager.handle_403(
                    exc, model=target_m, client=client, request_ctx=request_ctx,
                    generation=state,
                ):
                    if not auth_manager.force_recreate_signer:
                        ordinary_attempt += 1
                    continue
                raise
            if await handle_attempt_exception(
                exc,
                attempt=ordinary_attempt,
                auth_manager=auth_manager,
                generation=state,
                model_path=model_path,
                normalized_model=normalized.model if normalized else None,
                request_ctx=request_ctx,
                quota_switches=quota_switches,
            ):
                if isinstance(exc, UsageLimitExceeded):
                    quota_switches += 1
                else:
                    # 403 与 429 配额耗尽单独计数，普通失败不能借用认证重试预算。
                    ordinary_attempt += 1
                auth_manager.current_prepared = None
                auth_manager.pinned_ctx = None
                continue
            raise

    # 耗尽预算时保留最后一次故障类型，不能统一伪装成配额耗尽。
    error = last_error or TransportError("Request retry budget exhausted.")
    status_code, message, _ = classify_gemini_error_payload(error)
    raise HTTPException(status_code, detail={"message": message}) from error


async def _close_generation_task(
    task: asyncio.Task[GeminiGenerateContentResponse],
) -> None:
    # 响应结束时等待后台任务释放资源，任何清理错误都不能覆盖原响应错误。
    with CancelScope(shield=True):
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class _RequestStreamingResponse(StreamingResponse):
    """在真实 ASGI 生命周期结束时关闭迭代器和非流式生成任务。"""

    def __init__(
        self,
        content: AsyncGenerator[str | bytes, None],
        *,
        media_type: str,
        generation_task: asyncio.Task[GeminiGenerateContentResponse] | None = None,
    ) -> None:
        super().__init__(
            content,
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._iterator = content
        self._generation_task = generation_task

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # 首响应头就断开时，尚未启动的 body iterator 不会执行自身 finally。
            with CancelScope(shield=True):
                try:
                    await self._iterator.aclose()
                finally:
                    if self._generation_task is not None:
                        await _close_generation_task(self._generation_task)


async def handle_gemini_generate_content(
    model_path: str,
    req: GeminiGenerateContentRequest,
    client: AIStudioClient,
    *,
    stream: bool,
    is_admin: bool = False,
    post_transform: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
):
    model_path = model_path.strip()
    if stream:
        return _build_gemini_streaming_response(
            client=client, req=req, model_path=model_path, is_admin=is_admin
        )

    def _apply_transform(res: GeminiGenerateContentResponse) -> GeminiGenerateContentResponse:
        if post_transform is None:
            return res
        transformed = post_transform(res.model_dump(by_alias=True, exclude_none=True))
        return GeminiGenerateContentResponse.model_validate(transformed)

    # 启动非流式生成任务并提供防 524 代理超时的保活机制 (NONSTREAM_KEEPALIVE)
    gen_task = asyncio.create_task(_do_generate_content(model_path, req, client, is_admin=is_admin))
    try:
        # 前 10 秒直接等待结果；绝大多数请求在此期间返回标准对象
        res = await asyncio.wait_for(asyncio.shield(gen_task), timeout=10.0)
        return _apply_transform(res)
    except asyncio.CancelledError:
        # shield 不能让已断开的客户端留下后台生成任务。
        await _close_generation_task(gen_task)
        raise
    except TimeoutError:
        logger.info(
            "非流式请求耗时超过 10s，激活 HTTP 换行保活流: model=%s", model_path
        )

        async def keepalive_stream():
            try:
                yield b"\n"
                while not gen_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(gen_task), timeout=10.0)
                        break
                    except TimeoutError:
                        yield b"\n"
                res = _apply_transform(await gen_task)
                yield res.model_dump_json(by_alias=True, exclude_none=True).encode(
                    "utf-8"
                )
            except Exception as exc:
                code, msg, status_str = classify_gemini_error_payload(exc)
                err_payload = {
                    "error": {
                        "code": code,
                        "message": msg,
                        "status": status_str,
                    }
                }
                yield json.dumps(err_payload, ensure_ascii=False).encode("utf-8")
            finally:
                await _close_generation_task(gen_task)

        return _RequestStreamingResponse(
            keepalive_stream(),
            media_type="application/json",
            generation_task=gen_task,
        )


def format_sse_event(
    event_type: str,
    text: object,
    *,
    model_version: str | None = None,
    response_id: str | None = None,
    thought_signature: str | None = None,
) -> str | None:
    """Format a single Gemini streaming event into SSE chunk string."""
    if not text:
        return None

    parts: list[dict[str, object]] = []
    if event_type in ("body", "code_output"):
        p: dict[str, object] = {"text": str(text)}
        if thought_signature:
            p["thoughtSignature"] = thought_signature
        parts.append(p)
    elif event_type == "thinking":
        p = {"text": str(text), "thought": True}
        if thought_signature:
            p["thoughtSignature"] = thought_signature
        parts.append(p)
    elif event_type == "tool_calls":
        fc_list = text if isinstance(text, list) else []
        parts = [
            part.model_dump(mode="json", exclude_none=True)
            for part in to_gemini_parts("", function_calls=fc_list)
        ]
    elif event_type == "images":
        img_list = text if isinstance(text, list) else []
        parts = [
            part.model_dump(mode="json", exclude_none=True)
            for part in to_gemini_parts("", images=img_list)
        ]
    elif event_type == "reasoning_images":
        r_img_list = text if isinstance(text, list) else []
        parts = [
            part.model_dump(mode="json", exclude_none=True)
            for part in to_gemini_parts("", reasoning_images=r_img_list)
        ]
    elif event_type == "thought_signature":
        parts = [{"thoughtSignature": str(text)}]
    else:
        return None

    if (
        thought_signature
        and parts
        and event_type in ("tool_calls", "images", "reasoning_images")
    ):
        existing_signature = parts[0].get("thoughtSignature")
        if not existing_signature:
            parts[0]["thoughtSignature"] = thought_signature
        elif existing_signature != thought_signature:
            # 独立签名不能覆盖工具或图片自己的签名，按原顺序保留独立 Part。
            parts.insert(0, {"thoughtSignature": thought_signature})
    payload: dict[str, object] = {
        "candidates": [{"content": {"role": "model", "parts": parts}, "index": 0}]
    }
    if model_version:
        payload["modelVersion"] = model_version
    if response_id:
        payload["responseId"] = response_id
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def format_sse_usage(
    final_usage: dict[str, object] | None,
    *,
    finish_reason: str = "STOP",
    model_version: str | None = None,
    response_id: str | None = None,
) -> str:
    """Format final completion usage metadata into SSE chunk string."""
    effective_usage = final_usage or {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    usage_dict = to_gemini_usage_metadata(effective_usage).model_dump(
        mode="json", exclude_none=True
    )
    payload: dict[str, object] = {
        "candidates": [
            {
                "content": {"role": "model", "parts": []},
                "finishReason": finish_reason,
                "index": 0,
            }
        ],
        "usageMetadata": usage_dict,
    }
    if model_version:
        payload["modelVersion"] = model_version
    if response_id:
        payload["responseId"] = response_id
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def format_sse_error(exc: Exception) -> str:
    """Format exception into standard Gemini SSE error chunk."""
    code, msg, status_str = classify_gemini_error_payload(exc)
    return (
        "data: "
        + json.dumps(
            {
                "error": {
                    "code": code,
                    "message": msg,
                    "status": status_str,
                }
            },
            ensure_ascii=False,
        )
        + "\n\n"
    )


def _build_gemini_streaming_response(
    *,
    client: AIStudioClient,
    req: GeminiGenerateContentRequest,
    model_path: str,
    is_admin: bool = False,
) -> StreamingResponse:
    async def stream_with_retries():
        normalized = None
        request_ctx: SessionContext | None = None
        stream_start_time = time.perf_counter()
        try:
            logger.info(
                "流式请求: model=%s, 轮数=%d",
                model_path,
                len(req.contents),
            )
            final_usage: dict[str, object] | None = None
            final_finish_reason: str = "STOP"
            latest_response_id: str | None = None
            buffered_thought_sig: str | None = None
            stream_completed = False
            last_stream_error: Exception | None = None
            retry_limit = _retry_limit()
            quota_limit = _max_quota_switches()
            auth_manager = Auth403RetryManager()
            total_attempts = retry_limit + AUTH_403_MAX_RETRIES + quota_limit
            ordinary_attempt = 0
            quota_switches = 0
            for stream_attempt in range(total_attempts):
                if ordinary_attempt >= retry_limit:
                    break
                has_yielded_data = False
                last_stream_error = None
                final_usage = None
                final_finish_reason = "STOP"
                latest_response_id = None
                buffered_thought_sig = None
                normalized = normalize_gemini_request(req, model_path, is_admin=is_admin)
                state = _GenerationAttempt(normalized.model, estimate_normalized_input_tokens(normalized))
                try:
                    async with state.open(
                        stream_attempt, client, auth_manager, normalized=normalized,
                    ) as prepared:
                        async with aclosing(
                            client.stream_generate_content(
                                model=normalized.model, prepared=prepared
                            )
                        ) as events:
                            async for event_type, text in events:
                                state.observe(event_type, text)
                                if event_type == "usage":
                                    continue
                                elif event_type == "finish_reason":
                                    if text not in (None, 0, 22):
                                        final_finish_reason = (
                                            to_gemini_finish_reason(text)
                                            if isinstance(text, int)
                                            else str(text)
                                        )
                                elif event_type == "response_id":
                                    latest_response_id = str(text)
                                elif event_type == "thought_signature":
                                    if buffered_thought_sig:
                                        # 连续的独立签名按到达顺序输出，不能互相覆盖。
                                        chunk = format_sse_event(
                                            "thought_signature",
                                            buffered_thought_sig,
                                            model_version=normalized.model,
                                            response_id=latest_response_id,
                                        )
                                        if chunk:
                                            has_yielded_data = True
                                            yield chunk
                                    buffered_thought_sig = str(text)
                                elif event_type == "done":
                                    continue
                                else:
                                    chunk = format_sse_event(
                                        event_type,
                                        text,
                                        model_version=normalized.model,
                                        response_id=latest_response_id,
                                        thought_signature=buffered_thought_sig,
                                    )
                                    if chunk:
                                        buffered_thought_sig = None
                                        if not has_yielded_data:
                                            ttft_ms = (
                                                time.perf_counter() - stream_start_time
                                            ) * 1000
                                            logger.info(
                                                "流式首包到达: model=%s, ttft=%.1fms",
                                                normalized.model,
                                                ttft_ms,
                                            )
                                        has_yielded_data = True
                                        yield chunk
                        final_usage = state.settle()
                    if buffered_thought_sig:
                        chunk = format_sse_event(
                            "thought_signature",
                            buffered_thought_sig,
                            model_version=normalized.model,
                            response_id=latest_response_id,
                        )
                        buffered_thought_sig = None
                        if chunk:
                            has_yielded_data = True
                            yield chunk
                    auth_manager.current_prepared = None
                    stream_completed = True
                    break
                except Exception as exc:
                    # An emitted standalone signature cannot be replayed, but is not billable.
                    if state.has_meaningful_generation or has_yielded_data:
                        raise
                    request_ctx = state.ctx
                    last_stream_error = exc
                    if (
                        isinstance(exc, AuthError)
                        and not isinstance(
                            exc,
                            (
                                SessionExpiredError,
                                AccountVerificationRequiredError,
                                AccountRestrictedError,
                            ),
                        )
                    ):
                        target_m = normalized.model if normalized else model_path
                        if await auth_manager.handle_403(
                            exc,
                            model=target_m,
                            client=client,
                            request_ctx=request_ctx,
                            has_yielded_data=state.has_meaningful_generation,
                            generation=state,
                        ):
                            if not auth_manager.force_recreate_signer:
                                ordinary_attempt += 1
                            continue
                        raise
                    if await handle_attempt_exception(
                        exc,
                        attempt=ordinary_attempt,
                        auth_manager=auth_manager,
                        generation=state,
                        model_path=model_path,
                        normalized_model=normalized.model if normalized else None,
                        request_ctx=request_ctx,
                        has_yielded_data=state.has_meaningful_generation,
                        quota_switches=quota_switches,
                    ):
                        if isinstance(exc, UsageLimitExceeded):
                            quota_switches += 1
                        else:
                            ordinary_attempt += 1
                        auth_manager.current_prepared = None
                        auth_manager.pinned_ctx = None
                        continue
                    raise

            if not stream_completed and last_stream_error is not None:
                raise last_stream_error
            target_model = normalized.model if normalized else model_path
            if normalized is not None:
                runtime_state.record(
                    normalized.model,
                    "success",
                    usage=final_usage,
                    finish_reason=final_finish_reason,
                )
            elapsed_total_ms = (time.perf_counter() - stream_start_time) * 1000
            pt = final_usage.get("prompt_tokens") if final_usage else 0
            ct = final_usage.get("completion_tokens") if final_usage else 0
            logger.info(
                "流式完成: model=%s, 耗时=%.1fms, finish=%s, in=%s, out=%s",
                target_model,
                elapsed_total_ms,
                final_finish_reason,
                pt,
                ct,
            )
            yield format_sse_usage(
                final_usage,
                finish_reason=final_finish_reason,
                model_version=target_model,
                response_id=latest_response_id,
            )
        except Exception as exc:
            logger.warning("流式生成异常: model=%s, error=%s", model_path, exc)
            yield format_sse_error(exc)

    async def bounded_stream():
        deadline = get_running_loop().time() + STREAM_GENERATION_TIMEOUT_SEC
        stream = stream_with_retries()
        try:
            while True:
                async with timeout_at(deadline):
                    chunk = await anext(stream, None)
                if chunk is None:
                    break
                yield chunk
        except TimeoutError:
            yield format_sse_error(HTTPException(504, detail="Generation deadline exceeded"))
        finally:
            await stream.aclose()

    return _RequestStreamingResponse(
        bounded_stream(),
        media_type="text/event-stream",
    )


async def handle_gemini_decisions(
    req: GeminiCreateDecisionRequest,
    client: AIStudioClient,
) -> GeminiCreateDecisionResponse:
    last_error: Exception | None = None
    retry_limit = _retry_limit()
    auth_manager = Auth403RetryManager()
    total_attempts = retry_limit + AUTH_403_MAX_RETRIES
    ordinary_attempt = 0
    raw_model = req.model or "gemini-decision-1"
    norm_model = raw_model if raw_model.startswith("models/") else f"models/{raw_model}"
    for attempt in range(total_attempts):
        if ordinary_attempt >= retry_limit:
            break
        state = _GenerationAttempt(norm_model, 0)
        try:
            async with state.open(attempt, client, auth_manager, decision=req) as prepared:
                result = await client.create_decision(model=norm_model, prepared=prepared)
            raw_usage = result.get("usage")
            usage_map = raw_usage if isinstance(raw_usage, dict) else {}
            prompt_tokens = int(str(usage_map.get("total_input_tokens") or 0))
            total_tokens = int(str(usage_map.get("total_tokens") or prompt_tokens))
            rotator_usage: dict[str, object] = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": 0,
                "total_tokens": total_tokens,
            }
            state.usage = rotator_usage
            rotator_usage = state.settle()
            runtime_state.record(
                norm_model,
                "success",
                usage=rotator_usage,
                finish_reason="STOP",
            )
            raw_answers = result.get("answers")
            answers = raw_answers if isinstance(raw_answers, dict) else {}
            raw_mods = usage_map.get("input_tokens_by_modality")
            modalities = [
                GeminiDecisionModalityUsage(
                    modality=str(item.get("modality") or "text"),
                    tokens=int(str(item.get("tokens") or 0)),
                )
                for item in (raw_mods if isinstance(raw_mods, list) else [])
                if isinstance(item, dict)
            ]
            return GeminiCreateDecisionResponse(
                answers=answers,
                usage=GeminiDecisionUsageResponse(
                    total_input_tokens=prompt_tokens,
                    input_tokens_by_modality=modalities,
                    total_output_tokens=0,
                    total_tokens=total_tokens,
                ),
            )
        except Exception as exc:
            if state.has_meaningful_generation:
                raise
            request_ctx = state.ctx
            last_error = exc
            if isinstance(exc, AuthError) and not isinstance(
                exc,
                (
                    SessionExpiredError,
                    AccountVerificationRequiredError,
                    AccountRestrictedError,
                ),
            ):
                if await auth_manager.handle_403(
                    exc, model=norm_model, client=client, request_ctx=request_ctx,
                    generation=state,
                ):
                    if not auth_manager.force_recreate_signer:
                        ordinary_attempt += 1
                    continue
                raise
            if await handle_attempt_exception(
                exc,
                attempt=ordinary_attempt,
                auth_manager=auth_manager,
                generation=state,
                model_path=norm_model,
                normalized_model=norm_model,
                request_ctx=request_ctx,
            ):
                ordinary_attempt += 1
                auth_manager.current_prepared = None
                auth_manager.pinned_ctx = None
                continue
            raise

    # 普通预算耗尽后保留实际故障，不能将会话失效或传输失败改报日配额。
    error = last_error or TransportError("Request retry budget exhausted.")
    status_code, message, _ = classify_gemini_error_payload(error)
    raise HTTPException(status_code, detail={"message": message}) from error


async def handle_gemini_count_tokens(
    model_path: str,
    req: GeminiCountTokensRequest,
    client: AIStudioClient,
) -> GeminiCountTokensResponse:
    if req.generateContentRequest is not None:
        effective_req = req.generateContentRequest
    elif req.contents is not None:
        effective_req = GeminiGenerateContentRequest(
            contents=req.contents,
            systemInstruction=req.systemInstruction,
            tools=req.tools,
        )
    else:
        raise HTTPException(
            400,
            detail={
                "message": "contents or generateContentRequest is required",
                "type": "bad_request",
            },
        )

    if (
        effective_req.systemInstruction is not None
        and effective_req.systemInstruction.parts
    ) or effective_req.tools:
        # 当前计数 RPC 只承载 contents，拒绝静默丢弃会影响计数的字段。
        raise HTTPException(
            400,
            detail={
                "message": "countTokens currently supports contents only; systemInstruction and tools are not supported.",
                "type": "bad_request",
            },
        )

    normalized = normalize_gemini_request(effective_req, model_path)
    last_error: Exception | None = None
    retry_limit = _retry_limit()
    for attempt in range(retry_limit):
        ensured_ctx = await ensure_active_account(attempt, model=normalized.model, allow_ultra_spill=False)
        # 在请求进入客户端前绑定实际账号，失败时不读取已切换的全局会话。
        request_ctx = (
            ensured_ctx
            if isinstance(ensured_ctx, SessionContext)
            else _request_context_snapshot(client)
        )
        try:
            if isinstance(ensured_ctx, SessionContext):
                res = await client.count_tokens(
                    model=normalized.model,
                    contents=normalized.contents,
                    ctx=ensured_ctx,
                )
            else:
                res = await client.count_tokens(
                    model=normalized.model,
                    contents=normalized.contents,
                )
            raw_cached = res.get("cachedContentTokenCount")
            cached_count = (
                int(str(raw_cached))
                if raw_cached is not None and not isinstance(raw_cached, bool)
                else None
            )
            raw_details = res.get("promptTokensDetails")
            details = (
                [d for d in raw_details if isinstance(d, dict)]
                if isinstance(raw_details, list)
                else None
            )
            return GeminiCountTokensResponse(
                totalTokens=int(str(res.get("totalTokens") or 0)),
                cachedContentTokenCount=cached_count,
                promptTokensDetails=details,
            )
        except Exception as exc:
            last_error = exc
            if await handle_attempt_exception(
                exc,
                attempt=attempt,
                model_path=model_path,
                normalized_model=normalized.model,
                request_ctx=request_ctx,
            ):
                continue
            raise

    error = last_error or TransportError("Request retry budget exhausted.")
    status_code, message, _ = classify_gemini_error_payload(error)
    raise HTTPException(status_code, detail={"message": message}) from error
