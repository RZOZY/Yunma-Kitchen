"""Gemini response cleanup, non-streaming keepalives and bounded SSE delivery."""

from __future__ import annotations

import fastapi.responses


async def _close_generation_task(
    task: _svc.asyncio.Task[_svc.GeminiGenerateContentResponse],
) -> None:
    # 响应结束时等待后台任务释放资源，任何清理错误都不能覆盖原响应错误。
    with _svc.CancelScope(shield=True):
        if not task.done():
            task.cancel()
        await _svc.asyncio.gather(task, return_exceptions=True)


class _RequestStreamingResponse(fastapi.responses.StreamingResponse):
    """在真实 ASGI 生命周期结束时关闭迭代器和非流式生成任务。"""

    def __init__(
        self,
        content: _svc.AsyncGenerator[str | bytes, None],
        *,
        media_type: str,
        generation_task: _svc.asyncio.Task[_svc.GeminiGenerateContentResponse] | None = None,
    ) -> None:
        super().__init__(
            content,
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._iterator = content
        self._generation_task = generation_task

    async def __call__(self, scope: _svc.Scope, receive: _svc.Receive, send: _svc.Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # 首响应头就断开时，尚未启动的 body iterator 不会执行自身 finally。
            with _svc.CancelScope(shield=True):
                try:
                    await self._iterator.aclose()
                finally:
                    if self._generation_task is not None:
                        await _svc._close_generation_task(self._generation_task)


async def _generate_with_keepalive(
    model_path: str,
    req: _svc.GeminiGenerateContentRequest,
    client: _svc.AIStudioClient,
    *,
    is_admin: bool,
    post_transform: _svc.Callable[[dict[str, _svc.Any]], dict[str, _svc.Any]] | None,
) -> _svc.GeminiGenerateContentResponse | _svc._RequestStreamingResponse:
    def _apply_transform(
        res: _svc.GeminiGenerateContentResponse,
    ) -> _svc.GeminiGenerateContentResponse:
        if post_transform is None:
            return res
        transformed = post_transform(res.model_dump(by_alias=True, exclude_none=True))
        return _svc.GeminiGenerateContentResponse.model_validate(transformed)

    # 启动非流式生成任务并提供防 524 代理超时的保活机制 (NONSTREAM_KEEPALIVE)
    gen_task = _svc.asyncio.create_task(
        _svc._do_generate_content(model_path, req, client, is_admin=is_admin)
    )
    try:
        # 前 10 秒直接等待结果；绝大多数请求在此期间返回标准对象
        res = await _svc.asyncio.wait_for(_svc.asyncio.shield(gen_task), timeout=10.0)
        return _apply_transform(res)
    except _svc.asyncio.CancelledError:
        # shield 不能让已断开的客户端留下后台生成任务。
        await _svc._close_generation_task(gen_task)
        raise
    except TimeoutError:
        _svc.logger.info(
            "非流式请求耗时超过 10s，激活 HTTP 换行保活流: model=%s", model_path
        )

        async def keepalive_stream():
            try:
                yield b"\n"
                while not gen_task.done():
                    try:
                        await _svc.asyncio.wait_for(_svc.asyncio.shield(gen_task), timeout=10.0)
                        break
                    except TimeoutError:
                        yield b"\n"
                res = _apply_transform(await gen_task)
                yield res.model_dump_json(by_alias=True, exclude_none=True).encode(
                    "utf-8"
                )
            except Exception as exc:
                code, msg, status_str = _svc.classify_gemini_error_payload(exc)
                err_payload = {
                    "error": {
                        "code": code,
                        "message": msg,
                        "status": status_str,
                    }
                }
                yield _svc.json.dumps(err_payload, ensure_ascii=False).encode("utf-8")
            finally:
                await _svc._close_generation_task(gen_task)

        return _svc._RequestStreamingResponse(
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
            for part in _svc.to_gemini_parts("", function_calls=fc_list)
        ]
    elif event_type == "images":
        img_list = text if isinstance(text, list) else []
        parts = [
            part.model_dump(mode="json", exclude_none=True)
            for part in _svc.to_gemini_parts("", images=img_list)
        ]
    elif event_type == "reasoning_images":
        r_img_list = text if isinstance(text, list) else []
        parts = [
            part.model_dump(mode="json", exclude_none=True)
            for part in _svc.to_gemini_parts("", reasoning_images=r_img_list)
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
    return "data: " + _svc.json.dumps(payload, ensure_ascii=False) + "\n\n"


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
    usage_dict = _svc.to_gemini_usage_metadata(effective_usage).model_dump(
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
    return "data: " + _svc.json.dumps(payload, ensure_ascii=False) + "\n\n"


def format_sse_error(exc: Exception) -> str:
    """Format exception into standard Gemini SSE error chunk."""
    code, msg, status_str = _svc.classify_gemini_error_payload(exc)
    return (
        "data: "
        + _svc.json.dumps(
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
    client: _svc.AIStudioClient,
    req: _svc.GeminiGenerateContentRequest,
    model_path: str,
    is_admin: bool = False,
) -> _svc.StreamingResponse:
    async def stream_with_retries():
        normalized = None
        request_ctx: _svc.SessionContext | None = None
        stream_start_time = _svc.time.perf_counter()
        try:
            _svc.logger.info(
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
            retry_limit = _svc._retry_limit()
            quota_limit = _svc._max_quota_switches()
            auth_manager = _svc.Auth403RetryManager()
            total_attempts = retry_limit + _svc.AUTH_403_MAX_RETRIES + quota_limit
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
                normalized = _svc.normalize_gemini_request(req, model_path, is_admin=is_admin)
                state = _svc._GenerationAttempt(
                    normalized.model, _svc.estimate_normalized_input_tokens(normalized)
                )
                try:
                    async with state.open(
                        stream_attempt, client, auth_manager, normalized=normalized,
                    ) as prepared:
                        async with _svc.aclosing(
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
                                            _svc.to_gemini_finish_reason(text)
                                            if isinstance(text, int)
                                            else str(text)
                                        )
                                elif event_type == "response_id":
                                    latest_response_id = str(text)
                                elif event_type == "thought_signature":
                                    if buffered_thought_sig:
                                        # 连续的独立签名按到达顺序输出，不能互相覆盖。
                                        chunk = _svc.format_sse_event(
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
                                    chunk = _svc.format_sse_event(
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
                                                _svc.time.perf_counter() - stream_start_time
                                            ) * 1000
                                            _svc.logger.info(
                                                "流式首包到达: model=%s, ttft=%.1fms",
                                                normalized.model,
                                                ttft_ms,
                                            )
                                        has_yielded_data = True
                                        yield chunk
                        final_usage = state.settle()
                    if buffered_thought_sig:
                        chunk = _svc.format_sse_event(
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
                        isinstance(exc, _svc.AuthError)
                        and not isinstance(
                            exc,
                            (
                                _svc.SessionExpiredError,
                                _svc.AccountVerificationRequiredError,
                                _svc.AccountRestrictedError,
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
                    if await _svc.handle_attempt_exception(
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
                        if isinstance(exc, _svc.UsageLimitExceeded):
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
                _svc.runtime_state.record(
                    normalized.model,
                    "success",
                    usage=final_usage,
                    finish_reason=final_finish_reason,
                )
            elapsed_total_ms = (_svc.time.perf_counter() - stream_start_time) * 1000
            pt = final_usage.get("prompt_tokens") if final_usage else 0
            ct = final_usage.get("completion_tokens") if final_usage else 0
            _svc.logger.info(
                "流式完成: model=%s, 耗时=%.1fms, finish=%s, in=%s, out=%s",
                target_model,
                elapsed_total_ms,
                final_finish_reason,
                pt,
                ct,
            )
            yield _svc.format_sse_usage(
                final_usage,
                finish_reason=final_finish_reason,
                model_version=target_model,
                response_id=latest_response_id,
            )
        except Exception as exc:
            _svc.logger.warning("流式生成异常: model=%s, error=%s", model_path, exc)
            yield _svc.format_sse_error(exc)

    async def bounded_stream():
        # All retries and reads share this deadline, including time between yields.
        deadline = _svc.get_running_loop().time() + _svc.STREAM_GENERATION_TIMEOUT_SEC
        stream = stream_with_retries()
        try:
            while True:
                async with _svc.timeout_at(deadline):
                    chunk = await anext(stream, None)
                if chunk is None:
                    break
                yield chunk
        except TimeoutError:
            yield _svc.format_sse_error(_svc.HTTPException(504, detail="Generation deadline exceeded"))
        finally:
            await stream.aclose()

    return _svc._RequestStreamingResponse(
        bounded_stream(),
        media_type="text/event-stream",
    )


# Import after definitions so either module can be imported first.
from . import api_service_gemini as _svc  # noqa: E402
