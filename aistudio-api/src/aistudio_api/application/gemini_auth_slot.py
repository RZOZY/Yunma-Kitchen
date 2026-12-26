"""Account binding, signed request preparation and authentication retries."""

from __future__ import annotations


def _request_context_snapshot(client: _svc.AIStudioClient) -> _svc.SessionContext:
    """在签名前绑定本次账号，未知来源用空上下文阻止回退到新活跃账号。"""
    session = getattr(client, "session", None)
    context = getattr(session, "active_context", None) if session is not None else None
    return context if isinstance(context, _svc.SessionContext) else _svc.SessionContext()


def _request_account(
    request_ctx: _svc.SessionContext | None,
) -> tuple[_svc.AccountMeta | None, str | None]:
    """按本次请求凭据定位账号，显式未知来源不能落到新的全局账号。"""
    account_svc = _svc.runtime_state.account_service
    if account_svc is None:
        return None, None
    if request_ctx is not None:
        account_id = (_svc.Path(request_ctx.auth_file).parent.name
                      if request_ctx.auth_file else request_ctx.account_id)
        if not account_id:
            return None, None
        return account_svc.get_account(account_id), account_id
    account = account_svc.get_active_account()
    return account, account.id if account else None


def _bind_request_account_log(request_ctx: _svc.SessionContext | None) -> None:
    """将当前请求实际绑定的账号写入协程上下文槽，供请求日志准确归因。"""
    from aistudio_api.application import request_log

    acc, acc_id = _svc._request_account(request_ctx)
    if acc is not None or acc_id is not None:
        request_log.set_request_account(
            acc_id,
            getattr(acc, "email", None) if acc is not None else None,
            getattr(acc, "tier", None) if acc is not None else (
                request_ctx.tier if request_ctx is not None else None
            ),
        )


def _is_request_generation_current(request_ctx: _svc.SessionContext | None) -> bool:
    """认证结果只能影响生成该请求时使用的 Cookie 代际。"""
    account_svc = _svc.runtime_state.account_service
    if request_ctx is None or account_svc is None or not (request_ctx.auth_file or request_ctx.account_id):
        return True
    return bool(
        account_svc.is_cookie_generation_current(
            _svc.Path(request_ctx.auth_file).parent.name if request_ctx.auth_file else request_ctx.account_id,
            request_ctx.cookie_id,
        )
    )


def _record_request_rotator_event(
    event: _svc.Literal["auth_error", "rate_limited", "error", "success", "partial_usage"],
    *,
    model: str,
    request_ctx: _svc.SessionContext | None,
    usage: dict[str, object] | None = None,
    message: str | None = None,
    attempt_pt_date: str | None = None,
) -> None:
    """Usage belongs to the executing account, health only to current credentials."""
    account, account_id = _svc._request_account(request_ctx)
    if request_ctx is not None and (account is None or not account_id):
        return
    current = _svc._is_request_generation_current(request_ctx)
    if event not in ("success", "partial_usage") and not current:
        return
    _svc.record_rotator_event(
        event, model=model, usage=usage, account_id=account_id if request_ctx else None, message=message,
        attempt_pt_date=attempt_pt_date, update_health=current,
    )


def _is_prepared_binding_current(prepared: _svc.PreparedRequest) -> bool:
    """重放缓存签名时核对请求自身绑定账号的启用状态、代际、登录索引与订阅权益（不受其他并发请求切换全局活跃号干扰）。"""
    account_svc = _svc.runtime_state.account_service
    if account_svc is None:
        return True
    ctx = prepared.ctx
    if ctx is None or not ctx.auth_file:
        return False
    acc_id = _svc.Path(ctx.auth_file).parent.name
    account = account_svc.get_account(acc_id)
    if (
        account is None
        or not account.enabled
        or not _svc._is_request_generation_current(ctx)
        or ctx.auth_user != account.auth_user
    ):
        return False
    from aistudio_api.infrastructure.account.cookie_parser import normalize_benefit_tier

    return normalize_benefit_tier(ctx.tier) == normalize_benefit_tier(account.tier)


async def _prepare_content_request(
    client: _svc.AIStudioClient,
    normalized: _svc.NormalizedGeminiRequest,
    prepared: _svc.PreparedRequest | None,
    *,
    force_recreate_signer: bool = False,
    ctx: _svc.SessionContext | None = None,
) -> _svc.PreparedRequest:
    """显式持有本次签名快照，普通与流式请求共用相同的上下文绑定。"""
    if prepared is not None and not force_recreate_signer:
        if _svc._is_prepared_binding_current(prepared):
            # Reuse the signed payload, never a previous attempt's dispatch flags.
            return _svc.replace(prepared)
        _svc.logger.info("缓存签名的账户绑定已变化，重新准备请求")
    if isinstance(ctx, _svc.SessionContext):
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


def _check_region_error(exc: Exception) -> None:
    if _svc.is_region_restricted_payload(str(exc)):
        if _svc.runtime_state.rotator is not None:
            _svc.runtime_state.rotator.trigger_region_emergency_stop(str(exc))
        raise _svc.HTTPException(403, detail={
            "message": str(exc), "type": "region_blocked", "region_emergency_stop": True,
        }) from exc
    _svc.check_region_emergency()


class Auth403RetryManager:
    """Discard a rejected proof. Rebuild once, then isolate the failed generation."""

    def __init__(self, max_retries: int | None = None) -> None:
        self.count: int = 0
        self.max_retries: int = _svc.AUTH_403_MAX_RETRIES if max_retries is None else max_retries
        self.current_prepared: _svc.PreparedRequest | None = None
        self.pinned_ctx: _svc.SessionContext | None = None
        self.force_recreate_signer: bool = False

    def retry_context(self, model: str) -> _svc.SessionContext | None:
        """A queued retry must still be eligible after other requests finish."""
        ctx = self.pinned_ctx
        if ctx is None or _svc.runtime_state.account_service is None:
            return ctx
        account, account_id = _svc._request_account(ctx)
        if (not account or not account.enabled or not _svc._is_request_generation_current(ctx)
                or account.auth_user != ctx.auth_user or account.tier != ctx.tier):
            return None
        rotator = _svc.runtime_state.rotator
        if account_id and rotator and not rotator.is_account_available(account_id, model):
            return None
        return ctx

    async def handle_403(
        self,
        exc: Exception,
        *,
        model: str,
        client: _svc.AIStudioClient | None,  # noqa: ARG002 - retained for existing callers
        request_ctx: _svc.SessionContext | None = None,
        has_yielded_data: bool = False,
        generation: _svc._GenerationAttempt | None = None,
    ) -> bool:
        if request_ctx is None and self.current_prepared is not None:
            request_ctx = self.current_prepared.ctx
        self.current_prepared = None
        self.pinned_ctx = None
        self.force_recreate_signer = False
        _svc._check_region_error(exc)
        if (isinstance(exc, (_svc.AccountVerificationRequiredError, _svc.AccountRestrictedError))
                or _svc.is_account_verification_required_payload(str(exc))):
            return await _svc.handle_attempt_exception(
                exc, attempt=0, model_path=model, normalized_model=model,
                request_ctx=request_ctx, has_yielded_data=has_yielded_data,
            )
        if isinstance(exc, _svc.ModelLockedError) or _svc.is_model_unlocked_error_payload(str(exc)):
            if not has_yielded_data and _svc._is_request_generation_current(request_ctx):
                from aistudio_api.application.account_orchestrator import (
                    _try_switch_account_with_context,
                )
                from aistudio_api.infrastructure.account.cookie_parser import (
                    normalize_benefit_tier,
                )
                from aistudio_api.infrastructure.gateway.model_discovery import (
                    model_discovery,
                )

                account, failed_id = _svc._request_account(request_ctx)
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
                            _svc.Path(target.auth_file).parent.name if target.auth_file else ""
                        )
                        if target_id and target_id != failed_id:
                            self.pinned_ctx = target
                            return True
            raise _svc.HTTPException(
                403, detail={"message": str(exc), "type": "model_locked"}
            ) from exc
        if not _svc._is_request_generation_current(request_ctx):
            if not has_yielded_data:
                return True
            raise _svc.HTTPException(
                503, detail="Request credentials were replaced."
            ) from exc
        if has_yielded_data:
            return await _svc._expire_and_switch(exc, model, request_ctx, True)

        if self.count == 0 and self.max_retries > 0:
            if generation is None or not generation.usage_accounted:
                _svc._record_request_rotator_event("auth_error", model=model, request_ctx=request_ctx)
            self.count = 1
            self.pinned_ctx = request_ctx
            self.force_recreate_signer = True
            return True
        return await _svc._expire_and_switch(exc, model, request_ctx, has_yielded_data, generation)


async def _expire_and_switch(
    exc: Exception, model: str, ctx: _svc.SessionContext | None, has_yielded_data: bool,
    generation: _svc._GenerationAttempt | None = None,
) -> bool:
    _, failed_id = _svc._request_account(ctx)
    if not _svc._is_request_generation_current(ctx):
        if not has_yielded_data:
            return True
        raise _svc.HTTPException(503, detail="Request credentials were replaced.") from exc
    if failed_id:
        switched = await _svc.try_switch_account(
            model=model, failed_account_id=failed_id, is_session_expired=True,
            expected_cookie_id=ctx.cookie_id if ctx else None,
        )
        if generation is not None and generation.rpc_dispatched:
            generation.mark_accounted()  # record_session_expired counted this RPC.
        if switched and not has_yielded_data and _svc._retry_limit() > 1:
            return True
    status = 401 if isinstance(exc, _svc.SessionExpiredError) else 403
    message = _svc.classify_gemini_error_payload(exc)[1]
    raise _svc.HTTPException(status, detail={"message": message, "type": "auth_error"}) from exc


# Import after definitions so either module can be imported first.
from . import api_service_gemini as _svc  # noqa: E402
