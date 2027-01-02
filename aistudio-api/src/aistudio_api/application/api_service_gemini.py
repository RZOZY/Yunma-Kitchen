"""Gemini-compatible application service handlers."""

from __future__ import annotations

import asyncio as asyncio
import json as json
import os
import random as random
import re as re
import time as time
from asyncio import (
    get_running_loop as get_running_loop,
    timeout as timeout,
    timeout_at as timeout_at,
)
from collections.abc import AsyncGenerator as AsyncGenerator, Callable
from contextlib import (
    aclosing as aclosing,
    asynccontextmanager as asynccontextmanager,
)
from dataclasses import dataclass as dataclass, field as field, replace as replace
from pathlib import Path as Path
from typing import Any, Literal as Literal

from anyio import CancelScope as CancelScope
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError as RequestValidationError
from fastapi.responses import StreamingResponse as StreamingResponse
from starlette.types import Receive as Receive, Scope as Scope, Send as Send

from aistudio_api.api.response_models import (
    GeminiCandidateResponse as GeminiCandidateResponse,
    GeminiContentResponse as GeminiContentResponse,
    GeminiCountTokensResponse,
    GeminiCreateDecisionResponse,
    GeminiDecisionModalityUsage,
    GeminiDecisionUsageResponse,
    GeminiGenerateContentResponse as GeminiGenerateContentResponse,
)
from aistudio_api.api.responses import (
    to_gemini_parts as to_gemini_parts,
    to_gemini_usage_metadata as to_gemini_usage_metadata,
)
from aistudio_api.api.schemas import (
    GeminiCountTokensRequest,
    GeminiCreateDecisionRequest,
    GeminiGenerateContentRequest,
)
from aistudio_api.api.state import runtime_state
from aistudio_api.application.account_orchestrator import (
    MAX_RETRIES as MAX_RETRIES,
    reserve_generation as reserve_generation,
    bind_reserved_account as bind_reserved_account,
    check_region_emergency as check_region_emergency,
    ensure_active_account,
    record_rotator_event as record_rotator_event,
    try_switch_account as try_switch_account,
)
from aistudio_api.application.account_rotator import (
    get_pacific_date_key as get_pacific_date_key,
    is_daily_quota_message as is_daily_quota_message,
    parse_quota_reset_seconds as parse_quota_reset_seconds,
)
from aistudio_api.application.chat_service import (
    NormalizedGeminiRequest as NormalizedGeminiRequest,
    normalize_gemini_request,
)
from aistudio_api.application.token_estimator import (
    estimate_normalized_input_tokens as estimate_normalized_input_tokens,
    merge_or_estimate_usage as merge_or_estimate_usage,
)
from aistudio_api.domain.errors import (
    AccountRestrictedError,
    AccountVerificationRequiredError,
    AistudioError as AistudioError,
    AuthError,
    ModelLockedError as ModelLockedError,
    RequestError as RequestError,
    SessionExpiredError,
    StaleSessionError as StaleSessionError,
    TransportError,
    UsageLimitExceeded as UsageLimitExceeded,
    is_account_verification_required_payload as is_account_verification_required_payload,
    is_model_unlocked_error_payload as is_model_unlocked_error_payload,
    is_region_restricted_payload as is_region_restricted_payload,
    is_transient_rpc_error as is_transient_rpc_error,
    is_transport_error as is_transport_error,
    parse_upstream_grpc_error as parse_upstream_grpc_error,
)
from aistudio_api.infrastructure.account.account_store import AccountMeta as AccountMeta
from aistudio_api.infrastructure.gateway.client import (
    AIStudioClient,
    PreparedRequest as PreparedRequest,
)
from aistudio_api.infrastructure.gateway.session import SessionContext
from aistudio_api.infrastructure.gateway.wire_parser import (
    merge_usage_snapshots as merge_usage_snapshots,
)
from aistudio_api.infrastructure.utils.logger import get_logger

# Keep one patch point for routes, tests and the simulator. The implementation
# modules look up dependencies on this module when each request runs.
from .gemini_attempt import (
    _do_generate_content as _do_generate_content,
    _generate_with_retries as _generate_with_retries,
    _GenerationAttempt,
)
from .gemini_auth_slot import (
    Auth403RetryManager,
    _bind_request_account_log as _bind_request_account_log,
    _check_region_error as _check_region_error,
    _expire_and_switch as _expire_and_switch,
    _is_prepared_binding_current as _is_prepared_binding_current,
    _is_request_generation_current as _is_request_generation_current,
    _prepare_content_request as _prepare_content_request,
    _record_request_rotator_event as _record_request_rotator_event,
    _request_account as _request_account,
    _request_context_snapshot,
)
from .gemini_retry_policy import (
    active_account_cooldown_remaining as active_account_cooldown_remaining,
    classify_gemini_error_payload,
    clean_upstream_error_message as clean_upstream_error_message,
    handle_attempt_exception,
    _max_quota_switches as _max_quota_switches,
    _retry_limit,
)
from .gemini_streaming import (
    _build_gemini_streaming_response,
    _close_generation_task as _close_generation_task,
    format_sse_error as format_sse_error,
    format_sse_event as format_sse_event,
    format_sse_usage as format_sse_usage,
    _generate_with_keepalive,
    _RequestStreamingResponse as _RequestStreamingResponse,
)

logger = get_logger("api.gemini")

AUTH_403_MAX_RETRIES = 1

GENERATION_TIMEOUT_SEC = int(os.getenv("AISTUDIO_GENERATION_TIMEOUT_SEC", "360"))
STREAM_GENERATION_TIMEOUT_SEC = int(os.getenv("AISTUDIO_STREAM_TIMEOUT_SEC", "600"))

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
    return await _generate_with_keepalive(
        model_path, req, client, is_admin=is_admin, post_transform=post_transform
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
        ensured_ctx = await ensure_active_account(attempt, model=normalized.model)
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
