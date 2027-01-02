"""Gemini error classification, retry budgets and account switching."""

from __future__ import annotations

from aistudio_api.infrastructure.gateway.egress_gate import EgressBlocked, require_egress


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
        m = _svc.re.match(r"^HTTP\s+\d+:\s*(.*)$", inner)
        if m:
            inner = m.group(1).strip()
        else:
            break
    _, msg = _svc.parse_upstream_grpc_error(inner)
    return msg or inner


def active_account_cooldown_remaining(account_id: str | None, model: str) -> float:
    """查询账号在目标模型上的剩余冷却秒数，用于区分瞬时 RPM 限流与日配额耗尽。"""
    if not account_id:
        return 0.0
    rotator = _svc.runtime_state.rotator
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
    if isinstance(exc, _svc.SessionExpiredError):
        return (
            401,
            "All accounts have expired sessions. Please import fresh cookies.",
            "UNAUTHENTICATED",
        )
    if isinstance(exc, _svc.AuthError):
        return 403, str(exc), "PERMISSION_DENIED"
    if isinstance(exc, _svc.UsageLimitExceeded):
        return 429, str(exc), "RESOURCE_EXHAUSTED"
    if isinstance(exc, (ValueError, _svc.RequestValidationError)):
        return 400, str(exc), "INVALID_ARGUMENT"
    if isinstance(exc, _svc.HTTPException):
        status = exc.status_code
        detail = exc.detail
        raw_msg = detail.get("message") if isinstance(detail, dict) else detail
        msg = str(raw_msg) if raw_msg is not None else ""
        clean_msg = _svc.clean_upstream_error_message(msg)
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
    if isinstance(exc, _svc.RequestError):
        status = exc.status if exc.status > 0 else 500
        clean_msg = _svc.clean_upstream_error_message(str(exc))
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
    if isinstance(exc, _svc.TransportError):
        return 502, str(exc), "UNAVAILABLE"
    if isinstance(exc, _svc.AistudioError):
        return 500, str(exc), "INTERNAL"
    return 500, str(exc), "INTERNAL"


def _retry_limit() -> int:
    from aistudio_api.application import account_orchestrator
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_pool_capacity_settings,
    )

    if _svc.MAX_RETRIES != 3:
        return _svc.MAX_RETRIES
    if account_orchestrator.MAX_RETRIES != 3 or _svc.os.getenv("AISTUDIO_MAX_RETRIES"):
        return account_orchestrator.MAX_RETRIES
    return max(1, int(get_pool_capacity_settings()["switch_max_retries"]))


def _max_quota_switches() -> int:
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_pool_capacity_settings,
    )

    quota_cap = int(get_pool_capacity_settings()["quota_exhausted_switch_limit"])
    if quota_cap > 0:
        return quota_cap
    account_svc = _svc.runtime_state.account_service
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
    request_ctx: _svc.SessionContext | None = None,
    has_yielded_data: bool = False,
    quota_switches: int = 0,
    auth_manager: _svc.Auth403RetryManager | None = None,
    generation: _svc._GenerationAttempt | None = None,
) -> bool:
    """Handle per-attempt error classification and account switching.

    Returns True if the operation should be retried, or raises _svc.HTTPException / _svc.re-raises.
    """
    if isinstance(exc, EgressBlocked):
        raise _svc.HTTPException(503, detail=str(exc)) from exc
    retry_limit = _svc._retry_limit()
    if has_yielded_data or (generation is not None and generation.has_meaningful_generation):
        if isinstance(exc, _svc.HTTPException):
            raise exc
        code, msg, _ = _svc.classify_gemini_error_payload(exc)
        raise _svc.HTTPException(code, detail=msg) from exc
    _svc._check_region_error(exc)
    target_model = normalized_model or model_path
    excluded_ids = auth_manager.excluded_ids if auth_manager is not None else None
    if isinstance(exc, _svc.HTTPException):
        raise exc
    if _svc.is_account_verification_required_payload(str(exc)):
        exc = _svc.AccountVerificationRequiredError(str(exc))
    elif isinstance(exc, _svc.ModelLockedError) or (
        not isinstance(exc, (_svc.AccountVerificationRequiredError, _svc.AccountRestrictedError))
        and _svc.is_model_unlocked_error_payload(str(exc))
    ):
        manager = auth_manager if auth_manager is not None else _svc.Auth403RetryManager()
        return await manager.handle_403(
            exc, model=target_model, client=_svc.runtime_state.client, request_ctx=request_ctx,
            has_yielded_data=has_yielded_data, generation=generation,
        )
    elif isinstance(exc, _svc.RequestError):
        if exc.status == 429:
            exc = _svc.UsageLimitExceeded(str(exc))
        elif exc.status == 401:
            exc = _svc.SessionExpiredError(str(exc))
        elif exc.status == 403:
            exc = _svc.AuthError(str(exc))
    if isinstance(exc, _svc.StaleSessionError):
        if not has_yielded_data:
            _svc.logger.info("请求账号或凭据已失效，重新准备请求: model=%s", target_model)
            return True
        raise _svc.HTTPException(503, detail="Request credentials were replaced.") from exc
    account_svc = _svc.runtime_state.account_service
    active_acc, failed_id = _svc._request_account(request_ctx)

    def retry_after_refresh() -> bool:
        # A successful credential refresh bypasses record_session_expired.
        if generation is not None:
            generation.record_error()
        return True

    if isinstance(exc, _svc.SessionExpiredError):
        try:
            require_egress()
        except EgressBlocked as blocked:
            raise _svc.HTTPException(503, detail=str(blocked)) from blocked

    if isinstance(exc, _svc.AuthError) and not _svc._is_request_generation_current(request_ctx):
        if not has_yielded_data:
            _svc.logger.info("忽略旧 Cookie 代际的认证结果: account=%s", failed_id)
            return retry_after_refresh()
        raise _svc.HTTPException(503, detail="Request credentials were replaced.") from exc

    if isinstance(exc, ValueError):
        raise _svc.HTTPException(
            400, detail={"message": str(exc), "type": "bad_request"}
        ) from exc

    if isinstance(exc, _svc.AuthError) and not isinstance(
        exc, (_svc.AccountVerificationRequiredError, _svc.AccountRestrictedError)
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
                        _svc.runtime_state.client.session
                        if _svc.runtime_state.client
                        else None
                    )
                    require_egress()
                    rot_res = await account_svc.rotate_account_cookies(
                        active_acc.id, session
                    )
                    require_egress()
                    if rot_res.get("stale") is True or not _svc._is_request_generation_current(request_ctx):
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
                            _svc.logger.info(
                                "账号 %s 触发 401 后完成 PSIDTS 轮换并通过校验，原地重试",
                                active_acc.id,
                            )
                            return retry_after_refresh()
            except EgressBlocked as blocked:
                raise _svc.HTTPException(503, detail=str(blocked)) from blocked
            except Exception as rot_err:
                _svc.logger.debug("401 Cookie 轮换探测异常: %s", rot_err)

            # Rotation can fail even though a concurrent refresh left valid credentials on disk.
            try:
                verify_path = account_svc.get_account_auth_path(active_acc.id)
                fresh_disk_cookies = (
                    load_cookies_from_auth_file(verify_path)
                    if verify_path and _svc.Path(verify_path).is_file() else {}
                )
                if fresh_disk_cookies:
                    still_alive, _, _ = await verify_makersuite_auth(
                        fresh_disk_cookies, auth_user=active_acc.auth_user or "0"
                    )
                    if still_alive:
                        if not _svc._is_request_generation_current(request_ctx):
                            return retry_after_refresh()
                        session = getattr(_svc.runtime_state.client, "session", None)
                        if session is not None:
                            try:
                                await session.transition_to_account(str(verify_path), force_refresh=True)
                            except Exception:
                                _svc.logger.debug("Could not reload verified session", exc_info=True)
                        return retry_after_refresh()
            except EgressBlocked as blocked:
                raise _svc.HTTPException(503, detail=str(blocked)) from blocked
            except Exception:
                _svc.logger.debug("401 disk credential verification failed", exc_info=True)

        return await _svc._expire_and_switch(
            exc, target_model, request_ctx, has_yielded_data, generation, excluded_ids=excluded_ids,
        )

    if isinstance(exc, (_svc.AccountVerificationRequiredError, _svc.AccountRestrictedError)):
        rotator = _svc.runtime_state.rotator
        verification = isinstance(exc, _svc.AccountVerificationRequiredError)
        if failed_id and rotator is not None:
            if verification:
                rotator.record_verification_required(failed_id, reason=str(exc))
            else:
                rotator.record_restricted(failed_id, reason=str(exc))
        if failed_id and not has_yielded_data and await _svc.try_switch_account(
            model=target_model, failed_account_id=failed_id, immediate=True,
            expected_cookie_id=request_ctx.cookie_id if request_ctx else None,
            excluded_ids=excluded_ids,
        ):
            return True
        raise _svc.HTTPException(403, detail={
            "message": str(exc),
            "type": "verification_required" if verification else "restricted",
        }) from exc

    if isinstance(exc, _svc.RequestError) and exc.status == 503:
        if not has_yielded_data and attempt < retry_limit - 1:
            if await _svc.try_switch_account(
                model=target_model, failed_account_id=failed_id, immediate=True, excluded_ids=excluded_ids,
            ):
                return True
            rotator = _svc.runtime_state.rotator
            account_usable = True
            if rotator is not None and failed_id:
                account_usable = rotator.is_account_available(failed_id, model=target_model)
            if account_usable and attempt == 0:
                delay = _svc.random.uniform(1.5, 2.0)
                _svc.logger.warning(
                    "503 服务暂不可用且无其他可用账号切换，执行原地退避重试 (%d/%d): model=%s, account=%s, delay=%.2fs",
                    attempt + 1, 1, target_model, failed_id, delay,
                )
                await _svc.asyncio.sleep(delay)
                return True
        raise _svc.HTTPException(503, detail={"message": str(exc), "type": "unavailable"}) from exc

    if isinstance(exc, _svc.UsageLimitExceeded):
        _svc.runtime_state.record(target_model, "rate_limited")
        upstream_detail = _svc.clean_upstream_error_message(str(exc))
        # 把 Google 原文传下去，让 rotator 解析「resets in 11 hours」并据此冷却
        if generation is None or not generation.usage_accounted:
            if generation is not None:
                generation.mark_accounted()
            _svc._record_request_rotator_event(
                "rate_limited",
                model=target_model,
                request_ctx=request_ctx,
                message=exc.quota_detail,
            )
        _svc.logger.warning(
            "账号触发 429 限流: model=%s, detail=%s", target_model, upstream_detail
        )
        max_q_switches = _svc._max_quota_switches()
        if (
            retry_limit > 1
            and quota_switches < max_q_switches
            and not has_yielded_data
            and await _svc.try_switch_account(
                model=target_model, failed_account_id=failed_id, immediate=True, excluded_ids=excluded_ids,
            )
        ):
            _svc.logger.warning(
                "触发 429 限流，切换账号重试 (%d/%d): model=%s",
                quota_switches + 1,
                max_q_switches,
                target_model,
            )
            return True
        cooldown_remaining = _svc.active_account_cooldown_remaining(failed_id, target_model)
        is_daily_quota = (
            _svc.is_daily_quota_message(exc.quota_detail)
            or _svc.parse_quota_reset_seconds(exc.quota_detail) is not None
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
        _svc.logger.warning(
            "模型 %s 所有账号均在冷却中 (cooldown_remaining=%ds, daily_quota=%s)",
            target_model,
            int(cooldown_remaining),
            is_daily_quota,
        )
        raise _svc.HTTPException(
            429,
            detail={"message": message, "type": "rate_limit_exceeded"},
        ) from exc

    if (
        isinstance(exc, _svc.RequestError)
        and exc.status == 204
        and attempt < retry_limit - 1
        and not has_yielded_data
    ):
        _svc.logger.warning("收到上游 204 空响应，立即重试")
        return True

    # 针对 Google 上游偶发且完全随机的 RPC 路由 404 (Ambiguous request for service '' and method '/GenerativeService.*')：
    # 此报错为上游端点偶发抖动，在未产生输出时当场立即重试（严禁切号以防浪费配额，其他 404 严格按原样报错抛出）
    if (
        _svc.is_transient_rpc_error(exc)
        and not has_yielded_data
        and attempt < retry_limit - 1
    ):
        _svc.logger.warning(
            "上游 404 路由抖动，立即重试 (%d/%d): %s",
            attempt + 1,
            retry_limit,
            _svc.clean_upstream_error_message(str(exc)),
        )
        return True

    def record_failure() -> None:
        _svc.runtime_state.record(target_model, "errors")
        if generation is None or not generation.usage_accounted:
            if generation is not None:
                generation.mark_accounted()
            _svc._record_request_rotator_event("error", model=target_model, request_ctx=request_ctx)

    if _svc.is_transport_error(exc):
        # 传输失败只能使用普通预算，最后一次失败或已发出内容时不再切号。
        if not has_yielded_data and attempt < retry_limit - 1:
            _svc.logger.warning(
                "传输或签名异常，切换账号重试 (%d/%d): %s",
                attempt + 1,
                retry_limit,
                exc,
            )
            if await _svc.try_switch_account(
                model=target_model, failed_account_id=failed_id, excluded_ids=excluded_ids,
            ):
                _svc.logger.info("已切换账号重试 (%d/%d)", attempt + 1, retry_limit)
                return True
        record_failure()
        _svc.logger.warning("上游传输中断 (502): %s", exc)
        raise _svc.HTTPException(
            502, detail={"message": str(exc), "type": "upstream_error"}
        ) from exc
    if isinstance(exc, _svc.RequestError):
        clean_msg = _svc.clean_upstream_error_message(str(exc))
        status_code = exc.status if exc.status > 0 else 500
        error_type = (
            "bad_request"
            if status_code == 400
            else "not_found"
            if status_code == 404
            else "upstream_error"
        )
        _svc.logger.warning(
            "上游返回请求错误: status=%d, message=%s", status_code, clean_msg
        )
        raise _svc.HTTPException(
            status_code, detail={"message": clean_msg, "type": error_type}
        ) from exc

    if isinstance(exc, _svc.AistudioError):
        record_failure()
        _svc.logger.warning("服务端处理异常: %s", exc)
        raise _svc.HTTPException(
            500, detail={"message": str(exc), "type": "server_error"}
        ) from exc

    record_failure()
    _svc.logger.error("请求处理发生未捕获异常: %s", exc)
    _svc.logger.debug("异常堆栈详情:", exc_info=True)
    raise _svc.HTTPException(
        500, detail={"message": str(exc), "type": "server_error"}
    ) from exc


# Import after definitions so either module can be imported first.
from . import api_service_gemini as _svc  # noqa: E402
