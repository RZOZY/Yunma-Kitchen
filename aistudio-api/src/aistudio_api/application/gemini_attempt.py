"""Per-attempt slot ownership, usage settlement and non-streaming generation."""

from __future__ import annotations

import contextlib
import dataclasses

from . import request_log


@dataclasses.dataclass
class _GenerationAttempt:
    model: str
    est_input: int
    ctx: _svc.SessionContext | None = None
    pt_date: str = ""
    usage: dict | None = None
    visible: list[str] = dataclasses.field(default_factory=list)
    thinking: list[str] = dataclasses.field(default_factory=list)
    tools: list = dataclasses.field(default_factory=list)
    media_count: int = 0
    prepared: _svc.PreparedRequest | None = None
    usage_accounted: bool = False
    lease_id: str = dataclasses.field(default_factory=request_log.request_lease_id.get)

    @property
    def rpc_dispatched(self) -> bool:
        return self.prepared is not None and self.prepared.rpc_dispatched is True

    @property
    def has_meaningful_generation(self) -> bool:
        return bool(self.visible or self.thinking or self.tools or self.media_count)

    def observe(self, kind: str, value: object) -> None:
        if kind == "usage" and isinstance(value, dict):
            self.usage = _svc.merge_usage_snapshots(self.usage, value)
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
            self.usage = _svc.merge_or_estimate_usage(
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
            # Stream cleanup may settle this attempt from a different task context.
            with request_log.bind_request_lease(self.lease_id):
                _svc._record_request_rotator_event(
                    "partial_usage" if partial else "success", model=self.model,
                    request_ctx=self.ctx, usage=self.usage, attempt_pt_date=self.pt_date,
                    message="interrupted" if had_error else None,
                )
        return self.usage or {}

    def record_error(self) -> None:
        if not self.rpc_dispatched or self.usage_accounted:
            return
        self.mark_accounted()
        _svc._record_request_rotator_event("error", model=self.model, request_ctx=self.ctx)

    def _account_interruption(self, exc: BaseException, auth_manager: _svc.Auth403RetryManager) -> None:
        if self.usage_accounted or not (self.rpc_dispatched or self.has_meaningful_generation):
            return
        if self.has_meaningful_generation or isinstance(
            exc, (TimeoutError, _svc.asyncio.CancelledError, GeneratorExit, _svc.TransportError)
        ):
            self.settle(partial=True, had_error=isinstance(exc, Exception))
            return

        status = exc.status if isinstance(exc, _svc.RequestError) else getattr(exc, "status_code", None)
        if isinstance(exc, _svc.UsageLimitExceeded) or status == 429:
            self.mark_accounted()
            _svc._record_request_rotator_event(
                "rate_limited", model=self.model, request_ctx=self.ctx,
                message=exc.quota_detail if isinstance(exc, _svc.UsageLimitExceeded) else str(exc),
            )
            return

        # Expiring a session already increments requests and errors in the rotator.
        expires_session = (
            (status in (401, 403) and isinstance(exc, _svc.RequestError))
            or isinstance(exc, _svc.SessionExpiredError)
            or (type(exc) is _svc.AuthError and auth_manager.count >= auth_manager.max_retries)
        )
        if expires_session and _svc._request_account(self.ctx)[1]:
            return
        if isinstance(exc, (_svc.RequestError, _svc.HTTPException, _svc.AuthError)):
            self.record_error()

    @contextlib.asynccontextmanager
    async def open(
        self, attempt: int, client: _svc.AIStudioClient, auth_manager: _svc.Auth403RetryManager,
        *, normalized: _svc.NormalizedGeminiRequest | None = None,
        decision: _svc.GeminiCreateDecisionRequest | None = None,
    ):
        """Own the selected lane and PT balance through binding, signing and settlement."""
        async with contextlib.AsyncExitStack() as stack:
            ctx = auth_manager.retry_context(self.model)
            lease = None
            if _svc.runtime_state.rotator is not None:
                preferred = _svc._request_account(ctx)[1] if ctx else None
                # Reserve the input estimate plus any explicit output budget. Settlement
                # still uses observed usage and the original input-only fallback.
                output_budget = normalized.max_tokens if normalized is not None else None
                w_plus = max(0, self.est_input) + max(0, output_budget or 0)
                lease = await stack.enter_async_context(_svc.reserve_generation(
                    self.model, w_plus, preferred_account_id=preferred,
                    required_tiers=auth_manager.required_tiers,
                    excluded_ids=auth_manager.excluded_ids,
                ))
                self.pt_date = lease.pt_date
                if preferred != lease.account_id or auth_manager.retry_context(self.model) is None:
                    ctx = await _svc.bind_reserved_account(lease)
            else:
                self.pt_date = _svc.get_pacific_date_key()
                if ctx is None:
                    ctx = await _svc.ensure_active_account(attempt, model=self.model)
            request_ctx = ctx if isinstance(ctx, _svc.SessionContext) else _svc._request_context_snapshot(client)
            self.ctx = request_ctx
            force = auth_manager.force_recreate_signer
            auth_manager.force_recreate_signer = False
            auth_manager.current_prepared = None
            if normalized is not None:
                prepared = await _svc._prepare_content_request(
                    client, normalized, None, force_recreate_signer=force, ctx=request_ctx,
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
            _svc._bind_request_account_log(self.ctx)
            if lease is not None:
                if _svc._request_account(self.ctx)[1] != lease.account_id:
                    raise _svc.StaleSessionError("Signed account differs from the reserved account.")
                await lease.wait_for_launch()
                _svc.check_region_emergency()
                aid, norm_m = lease.account_id, lease.norm_m
                account = lease.rotator._store.get_account(aid)
                if (
                    not account or not account.enabled
                    or not _svc._is_request_generation_current(self.ctx)
                    or (account.auth_user or "0") != (self.ctx.auth_user or "0")
                    or not lease.rotator._tier_allowed(norm_m, account.tier)
                    or not lease.rotator.is_account_available(aid, norm_m)
                ):
                    lease.release()
                    auth_manager.excluded_ids.add(aid)
                    raise _svc.StaleSessionError("Reserved account lost launch eligibility.")
            auth_manager.current_prepared = prepared
            try:
                yield prepared
            except BaseException as exc:
                try:
                    self._account_interruption(exc, auth_manager)
                except Exception:
                    _svc.logger.exception("上游请求记账失败: model=%s", self.model)
                raise
            finally:
                auth_manager.current_prepared = None


async def _do_generate_content(
    model_path: str,
    req: _svc.GeminiGenerateContentRequest,
    client: _svc.AIStudioClient,
    *, is_admin: bool = False,
) -> _svc.GeminiGenerateContentResponse:
    # Native Gemini and OpenAI share one deadline across all attempts.
    try:
        async with _svc.timeout(_svc.GENERATION_TIMEOUT_SEC):
            return await _svc._generate_with_retries(model_path, req, client, is_admin=is_admin)
    except TimeoutError as exc:
        raise _svc.HTTPException(504, detail="Generation deadline exceeded") from exc


async def _generate_with_retries(
    model_path: str,
    req: _svc.GeminiGenerateContentRequest,
    client: _svc.AIStudioClient,
    *, is_admin: bool = False,
) -> _svc.GeminiGenerateContentResponse:
    last_error: Exception | None = None
    retry_limit = _svc._retry_limit()
    quota_limit = _svc._max_quota_switches()
    auth_manager = _svc.Auth403RetryManager()
    total_attempts = retry_limit + _svc.AUTH_403_MAX_RETRIES + quota_limit
    ordinary_attempt = 0
    quota_switches = 0

    for attempt in range(total_attempts):
        if ordinary_attempt >= retry_limit:
            break
        state = _svc._GenerationAttempt(model_path, 0)
        normalized = None
        try:
            normalized = _svc.normalize_gemini_request(req, model_path, is_admin=is_admin)
            state = _svc._GenerationAttempt(
                normalized.model, _svc.estimate_normalized_input_tokens(normalized)
            )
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
            final_fr = _svc.to_gemini_finish_reason(
                output.candidates[0].finish_reason if output.candidates else None
            )
            _svc.runtime_state.record(
                normalized.model,
                "success",
                usage=usage,
                finish_reason=final_fr,
            )
            pt = usage["prompt_tokens"]
            ct = usage["completion_tokens"]
            _svc.logger.info(
                "非流式完成: model=%s, finish=%s, in=%s, out=%s",
                normalized.model,
                final_fr,
                pt,
                ct,
            )
            cand = output.candidates[0] if output.candidates else None
            return _svc.GeminiGenerateContentResponse(
                candidates=[
                    _svc.GeminiCandidateResponse(
                        content=_svc.GeminiContentResponse(
                            parts=_svc.to_gemini_parts(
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
                usageMetadata=_svc.to_gemini_usage_metadata(usage),
                modelVersion=normalized.model,
                responseId=output.response_id or None,
            )
        except Exception as exc:
            if state.has_meaningful_generation:
                raise
            request_ctx = state.ctx
            last_error = exc
            if isinstance(exc, _svc.AuthError) and not isinstance(
                exc,
                (
                    _svc.SessionExpiredError,
                    _svc.AccountVerificationRequiredError,
                    _svc.AccountRestrictedError,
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
            if await _svc.handle_attempt_exception(
                exc,
                attempt=ordinary_attempt,
                auth_manager=auth_manager,
                generation=state,
                model_path=model_path,
                normalized_model=normalized.model if normalized else None,
                request_ctx=request_ctx,
                quota_switches=quota_switches,
            ):
                if isinstance(exc, _svc.UsageLimitExceeded):
                    quota_switches += 1
                else:
                    # 403 与 429 配额耗尽单独计数，普通失败不能借用认证重试预算。
                    ordinary_attempt += 1
                auth_manager.current_prepared = None
                auth_manager.pinned_ctx = None
                continue
            raise

    # 耗尽预算时保留最后一次故障类型，不能统一伪装成配额耗尽。
    error = last_error or _svc.TransportError("Request retry budget exhausted.")
    status_code, message, _ = _svc.classify_gemini_error_payload(error)
    raise _svc.HTTPException(status_code, detail={"message": message}) from error


# Import after definitions so either module can be imported first.
from . import api_service_gemini as _svc  # noqa: E402
