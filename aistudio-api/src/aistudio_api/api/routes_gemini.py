"""Gemini-compatible API routes.

模型别名约定（见 application/model_alias.py）：

    /v1beta/models/抗截断-gemini-4-argon:generateContent  → 走抗截断
    /v1beta/models/gemini-4-argon:generateContent        → 直连

别名在进入服务层**之前**就被剥掉，所以轮换始终按真实模型算号池。
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import Message, Receive, Scope, Send

from aistudio_api.api.response_models import (
    GeminiCountTokensResponse,
    GeminiCreateDecisionResponse,
    GeminiGenerateContentResponse,
)
from aistudio_api.application.api_service_gemini import (
    handle_gemini_count_tokens,
    handle_gemini_decisions,
    handle_gemini_generate_content,
)
from aistudio_api.application.model_alias import split_model_alias
from aistudio_api.application.output_policy import apply_output_policy
from aistudio_api.application import request_log, response_cache
from aistudio_api.application.tool_guard import apply_forced_tool_hint
from aistudio_api.application.transport_tool import (
    prepare_transport_tool,
    restore_transport_response,
    stream_with_transport_tool,
)
from aistudio_api.infrastructure.gateway.client import AIStudioClient
from aistudio_api.infrastructure.utils.logger import get_logger

from .dependencies import _extract_request_token, get_client, get_runtime_state, is_trusted_admin_request
from .schemas import (
    GeminiCountTokensRequest,
    GeminiCreateDecisionRequest,
    GeminiGenerateContentRequest,
)

logger = get_logger("routes.gemini")


class PoolStateRoute(APIRoute):
    """Stamp the final JSON, error or stream headers without buffering the body."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_version(message: Message) -> None:
            if message["type"] == "http.response.start":
                rotator = get_runtime_state().rotator
                if rotator is not None:
                    headers = MutableHeaders(scope=message)
                    headers["X-AiStudio-Pool-State-Version"] = rotator.state_version_token()
            await send(message)

        # Both OpenAI and Gemini use this route. Keep the lease through the last SSE frame.
        with request_log.bind_request_lease(Headers(scope=scope).get("X-Zy-Lease-Id", "")):
            await super().handle(scope, receive, send_with_version)


router = APIRouter(route_class=PoolStateRoute)


def _prepare_payload(
    req: GeminiGenerateContentRequest,
    mode: str,
    *,
    model: str,
    api_key: str | None = None,
) -> tuple[GeminiGenerateContentRequest, dict[str, object]]:
    """输出长度策略 + （非工具包裹模式下的）强制工具指令。"""
    from aistudio_api.application import search_settings

    payload = req.model_dump(by_alias=True, exclude_none=True)
    payload = search_settings.strip_search_tools_gemini(payload, api_key=api_key)
    payload, _ = apply_output_policy(payload, model=model)
    if mode != "transport_tool":
        payload, _ = apply_forced_tool_hint(payload)
    return GeminiGenerateContentRequest.model_validate(payload), payload



@router.post(
    "/v1beta/{model_path:path}:generateContent",
    response_model=GeminiGenerateContentResponse,
)
async def generate_content(
    model_path: str,
    req: GeminiGenerateContentRequest,
    request: Request,
    response: Response,
    client: AIStudioClient = Depends(get_client),
):
    # 先剥别名：后续所有环节（轮换、上游调用）都用真实模型名
    real_model, mode = split_model_alias(model_path)
    logger.debug(
        "收到 generateContent: 请求模型=%s 真实模型=%s 抗截断=%s",
        model_path,
        real_model,
        mode,
    )

    # 命中「重放缓存」就直接返回，不打上游
    cached = response_cache.take(real_model)
    if cached:
        logger.info("响应缓存命中(重放): model=%s, %d 字", real_model, len(cached["text"]))
        response.headers["X-Aistudio-Cache"] = "hit"
        return response_cache.build_gemini_payload(
            cached["text"], cached.get("finish_reason"), cached.get("usage")
        )

    is_admin = is_trusted_admin_request(request)
    req, payload = _prepare_payload(req, mode, model=real_model, api_key=_extract_request_token(request))

    if mode == "transport_tool":
        wrapped, tool_name = prepare_transport_tool(payload)
        transform = (
            (lambda out: restore_transport_response(out, tool_name))
            if tool_name
            else None
        )
        return await handle_gemini_generate_content(
            real_model,
            GeminiGenerateContentRequest.model_validate(wrapped),
            client,
            stream=False,
            is_admin=is_admin,
            post_transform=transform,
        )

    return await handle_gemini_generate_content(real_model, req, client, stream=False, is_admin=is_admin)


@router.post("/v1beta/{model_path:path}:streamGenerateContent")
async def stream_generate_content(
    model_path: str,
    req: GeminiGenerateContentRequest,
    request: Request,
    client: AIStudioClient = Depends(get_client),
):
    real_model, mode = split_model_alias(model_path)
    logger.debug(
        "收到 streamGenerateContent: 请求模型=%s 真实模型=%s 抗截断=%s",
        model_path,
        real_model,
        mode,
    )

    # 命中「重放缓存」：用一帧 SSE 把缓存正文发回去，不打上游
    cached = response_cache.take(real_model)
    if cached:
        logger.info(
            "响应缓存命中(重放·流式): model=%s, %d 字", real_model, len(cached["text"])
        )
        from aistudio_api.application.api_service_gemini import format_sse_usage

        async def _cached_stream():
            body = {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": cached["text"]}],
                        },
                        "index": 0,
                    }
                ]
            }
            yield "data: " + json.dumps(body, ensure_ascii=False) + "\n\n"
            yield format_sse_usage(
                cached.get("usage"), finish_reason=cached.get("finish_reason") or "STOP"
            )

        return StreamingResponse(
            _cached_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Aistudio-Cache": "hit"},
        )

    is_admin = is_trusted_admin_request(request)
    req, payload = _prepare_payload(req, mode, model=real_model, api_key=_extract_request_token(request))

    if mode == "transport_tool":
        wrapped, tool_name = prepare_transport_tool(payload)
        response = await handle_gemini_generate_content(
            real_model,
            GeminiGenerateContentRequest.model_validate(wrapped),
            client,
            stream=True,
            is_admin=is_admin,
        )
        if not isinstance(response, StreamingResponse) or not tool_name:
            return response
        return StreamingResponse(
            stream_with_transport_tool(response.body_iterator, tool_name),
            media_type=response.media_type,
            headers=dict(response.headers),
        )

    return await handle_gemini_generate_content(
        real_model, req, client, stream=True, is_admin=is_admin
    )


@router.post(
    "/v1beta/{model_path:path}:countTokens",
    response_model=GeminiCountTokensResponse,
)
async def count_tokens(
    model_path: str,
    req: GeminiCountTokensRequest,
    client: AIStudioClient = Depends(get_client),
):
    real_model, _ = split_model_alias(model_path)
    logger.debug("收到 countTokens 请求: model=%s", real_model)
    return await handle_gemini_count_tokens(real_model, req, client)


@router.post(
    "/v1beta/decisions",
    response_model=GeminiCreateDecisionResponse,
)
async def create_decision(
    req: GeminiCreateDecisionRequest,
    client: AIStudioClient = Depends(get_client),
):
    logger.debug("收到 decisions 请求: model=%s", req.model)
    return await handle_gemini_decisions(req, client)
