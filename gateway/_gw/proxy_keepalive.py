from __future__ import annotations

import asyncio
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from .facade import gw

# Keep postponed annotations resolvable by typing.get_type_hints.
zy_db = gw().zy_db

__all__ = (
    'proxy', '_QuotaStream', '_newline_keepalive', '_sse_with_ping',
)


async def proxy(request: Request, path: str) -> Response:
    if path.startswith(("__zy/admin/", "admin/", "upstream/")) and not gw()._is_admin_entry(request):
        return gw().admin_auth.missing()
    assert gw()._client is not None
    gw()._stats["requests"] += 1

    body = await request.body()
    headers = gw()._fwd_headers(request)
    url = gw()._target(path, request)
    method = request.method

    normalized = path.rstrip("/")
    is_chat = normalized.endswith("v1/chat/completions")
    is_gemini_gen, is_gemini_stream, gemini_model = gw()._parse_gemini_route(normalized)
    is_gen_call = is_chat or is_gemini_gen

    # ---------- 朋友子域名：校验当天 slug + 放行 /v1, /v1beta 与公益门户 ----------
    host = gw()._host_of(request)
    slug = gw()._slug_of(host)
    if slug and slug != gw().ADMIN_SLUG:
        allowed = gw()._allowed_slug()
        if allowed and slug != allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
        _slug_ok = (
            normalized in ("", "portal", "my", "__gateway/my-quota")
            or normalized.startswith(("v1/", "v1beta/", "auth/discord/", "api/portal/"))
            or normalized in ("v1", "v1beta")
        )
        if method != "OPTIONS" and not _slug_ok:
            return gw()._slug_reject("该地址只提供公益门户与 API 服务。")

    # ---------- 临时域名（*.trycloudflare.com）：只认当前那一个 ----------
    reject = gw()._quick_guard(host, method, normalized, request)
    if reject is not None:
        return reject

    # ---------- 严格屏蔽未授权 /api/*、/config、/api-keys 等内部路径 ----------
    is_api_route = (
        normalized in ("v1", "v1beta")
        or normalized.startswith(("v1/", "v1beta/"))
        or is_gen_call
    )
    if not is_api_route:
        if gw()._is_admin_entry(request) and method in ("GET", "HEAD") and normalized == "":
            if gw()._admin_cookie_ok(request):
                return gw().RedirectResponse(url="/admin", status_code=302)
            return gw().RedirectResponse(url="/login", status_code=302)
        return gw().JSONResponse({"error": "not found"}, status_code=404)

    wants_stream = is_gemini_stream
    if is_chat and body:
        try:
            parsed = gw().json.loads(body)
            if isinstance(parsed, dict):
                raw_model = parsed.get("model")
                if isinstance(raw_model, str) and raw_model != raw_model.strip():
                    parsed["model"] = raw_model.strip()
                    body = gw().json.dumps(parsed, ensure_ascii=False).encode("utf-8")
                wants_stream = bool(parsed.get("stream"))
        except Exception:
            pass

    # 思考强度强制改写（上游的 low 会被客户端传的 high 顶掉，这里兜住）
    if is_chat and body and gw().FORCE_THINKING:
        body = gw()._rewrite_thinking(body)

    # 流式补 include_usage，否则上游不回 usage，日志里 Token 永远是空的
    if is_chat and wants_stream and body:
        body = gw()._ensure_stream_usage(body)

    api_key = gw()._api_key(request)
    _zkey: dict[str, Any] | None = None
    _verified_tok: dict[str, Any] | None = None
    if method != "OPTIONS" and is_api_route:
        _zkey, _verified_tok = await gw()._verify_any_key(api_key)
        if _zkey is None and _verified_tok is None:
            return gw()._oa_error(401, "无效或已禁用的 API 密钥", "authentication_error")

    _allow_search = (
        bool(_zkey.get("allow_web_search", True))
        if _zkey is not None
        else (bool(_verified_tok.get("allow_web_search", True)) if _verified_tok is not None else True)
    )
    if is_gen_call and body and not _allow_search:
        body = gw()._strip_search_tools_from_body(body)

    headers = gw()._upstream_headers(headers)
    model = (gw()._model_of(body) if is_chat else gemini_model.strip()) if is_gen_call else ""
    if gw().zy_normalize_base_model(model) in gw().RETIRED_GOOGLE_MODELS or (
        _zkey is not None
        and gw().is_google_family_model(model)
        and gw().zy_resolve_bucket(model, gw().zy_db.get_store().list_buckets()) == "other"
    ):
        return gw()._oa_error(400, gw().MODEL_RETIRED_MESSAGE, "model_retired")
    protocol_name = "gemini" if is_gemini_gen else "openai"

    # ---------- 非对话生成路径（如 GET /v1beta/models 等）：纯透传 ----------
    _req_client_ua = request.headers.get("user-agent", "")
    _req_client_ip = gw()._client_ip(request)
    if not is_gen_call:
        if _zkey is not None:
            _ok_acc, _acc_code, _acc_type, _acc_msg, _zp = gw().zy_db.get_store().check_non_gen_key_access(
                _zkey,
                client_ua=_req_client_ua,
                client_ip=_req_client_ip,
            )
            if not _ok_acc:
                return gw()._oa_error(_acc_code, _acc_msg, _acc_type)
            gw().zy_discord_auth.maybe_schedule_background_reverify(
                client=gw()._client,
                store=gw().zy_db.get_store(),
                discord_id=_zkey.get("discord_id"),
            )
        gw()._stats["passthrough"] += 1
        try:
            resp = await gw()._client.request(method, url, headers=headers, content=body)
        except Exception as exc:  # noqa: BLE001
            return gw()._oa_error(502, "网关连接上游失败，请稍后重试", "api_error")

        return gw().Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=gw()._back_headers(resp),
        )

    _t0 = gw().time.time()
    if _zkey is not None:
        _kid, _kname = str(_zkey["key_id"]), str(_zkey["name"])
    else:
        _kid, _kname = gw()._key_label(api_key) if api_key else ("anonymous", "")

    # ---------- 虚拟模型：查询额度（不消耗配额，不打上游） ----------
    if is_chat and model == "查询额度":
        q_resp = await gw()._serve_quota_query_model(api_key, _verified_tok or _zkey, wants_stream)
        gw().log_store.record(
            key_id=_kid, key_name=_kname, model=model,
            status=200, duration_ms=(gw().time.time() - _t0) * 1000,
            is_cache=True, is_stream=wants_stream,
        )
        return q_resp

    # ---------- 虚拟缓存模型：<model>-缓存 直接回放，不打上游 ----------
    if is_chat and model:
        base = gw()._cache_base_model(model)
        if base is not None:
            cached_resp = await gw()._serve_cached_model(api_key, base, model, wants_stream)
            gw().log_store.record(
                key_id=_kid, key_name=_kname, model=model,
                status=cached_resp.status_code,
                duration_ms=(gw().time.time() - _t0) * 1000,
                is_cache=True, is_stream=wants_stream,
                error_type="" if cached_resp.status_code == 200 else "invalid_request_error",
            )
            return cached_resp

    # ---------- 缓存重放（显式 arm，一次性；不占配额，必须在配额检查之前） ----------
    if is_chat and not wants_stream:
        replay = gw().cache_store.take(api_key, model)
        if replay:
            gw()._stats["cache_replay"] += 1
            gw().log_store.record(
                key_id=_kid, key_name=_kname, model=model,
                status=200, duration_ms=(gw().time.time() - _t0) * 1000,
                is_cache=True, is_stream=False,
            )
            return gw()._cache_replay_response(model, replay)

    # ---------- Yunma-Kitchen 分 Key 权限 / 饭票续期 / UA 安全 / RPM / 模型桶配额并发预占 ----------
    if _verified_tok is not None or (_zkey is not None and _zkey.get("owner_type") == "manual"):
        headers["X-Egg-Is-Admin"] = "1"
    if _zkey is not None and _zkey.get("discord_id"):
        headers["X-Egg-Discord-Id"] = str(_zkey["discord_id"])
    zy_res: zy_db.QuotaReservation | None = None
    if _zkey is not None and is_gen_call and model:
        dec = gw().zy_db.get_store().acquire_quota_slot(
            api_key,
            model,
            client_ua=_req_client_ua,
            client_ip=_req_client_ip,
            request_body=body,
            protocol=protocol_name,
        )
        if not dec.allowed:
            extra_hdrs: dict[str, str] = {}
            if dec.retry_after > 0:
                extra_hdrs["Retry-After"] = str(dec.retry_after)
            if dec.limit != gw().zy_db.UNLIMITED:
                extra_hdrs["X-Gateway-Quota-Used"] = str(dec.used)
                extra_hdrs["X-Gateway-Quota-Limit"] = str(dec.limit)
            gw().zy_db.get_store().record_log(
                key_id=_kid,
                key_name=_kname,
                discord_id=_zkey.get("discord_id"),
                protocol=protocol_name,
                model=model,
                bucket_id=dec.bucket_id,
                status_code=dec.status_code,
                duration_ms=(gw().time.time() - _t0) * 1000,
                is_stream=wants_stream,
                error_type=dec.error_type,
                error_message=dec.message,
                save_payload=False,
                client_ua=gw().zy_db.normalize_ua(_req_client_ua),
                client_ip=_req_client_ip,
                ua_flagged=dec.ua_flagged,
            )
            return gw()._oa_error(
                dec.status_code,
                dec.message,
                dec.error_type or "rate_limit_error",
                extra_headers=extra_hdrs or None,
            )
        zy_res = dec.reservation
        with gw().contextlib.suppress(Exception):
            gw().zy_discord_auth.maybe_schedule_background_reverify(
                client=gw()._client,
                store=gw().zy_db.get_store(),
                discord_id=_zkey.get("discord_id"),
            )
    elif is_gen_call and model:
        # 兼容旧版 token_store 配额检查
        allowed, used, quota = gw().quota_store.check(api_key, model)
        if not allowed:
            gw().log_store.record(
                key_id=_kid, key_name=_kname, model=model,
                status=429, duration_ms=(gw().time.time() - _t0) * 1000,
                error_type="rate_limit_error",
                error_message=f"已用 {used} / 上限 {quota}",
                quota_used=used, quota_limit=quota,
            )
            return gw()._oa_error(
                429,
                f"模型「{model}」的调用次数已用完（已用 {used} / 上限 {quota}）。",
                "rate_limit_error",
                extra_headers={"X-Gateway-Quota-Used": str(used), "X-Gateway-Quota-Limit": str(quota)},
            )

    # ---------- 流式：透传 + SSE 注释心跳 + 收集正文 ----------
    handed_off = False
    task = None
    try:
        if wants_stream:
            gw()._stats["keepalive_stream"] += 1
            source = _Events()
            task = asyncio.create_task(source.read(method, url, headers, body))
            ready = await _wait_first(request, source.first)
            early_error = source.first.result() if ready else None
            if not ready and source.http_status is not None:
                early_error = gw()._parse_upstream_error(b"", source.http_status)
            if early_error:
                code, kind, message = early_error
                if zy_res is not None:
                    gw().zy_db.get_store().release_quota_slot(zy_res, record_error=True)
                    gw().zy_db.get_store().record_log(
                        key_id=_kid, key_name=_kname, discord_id=zy_res.discord_id,
                        protocol=protocol_name, model=model, bucket_id=zy_res.bucket_id,
                        status_code=code, duration_ms=(gw().time.time()-_t0)*1000,
                        is_stream=True, error_type=kind, error_message=message, save_payload=False)
                gw().log_store.record(key_id=_kid, key_name=_kname, model=model,
                    status=code, duration_ms=(gw().time.time()-_t0)*1000, is_stream=True,
                    error_type=kind, error_message=message)
                return gw()._oa_error(code, message, kind)
            response = gw()._QuotaStream(
                gw()._sse_with_ping(
                    method, url, headers, body, api_key, model, _kid, _kname, _t0,
                    source=source, rt=task, delayed=not ready,
                    zy_res=zy_res, protocol_name=protocol_name,
                ),
                reservation=zy_res, task=task,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "X-Gateway-Mode": "sse-ping",
                },
            )
            handed_off = True
            return response

        # ---------- 非流式：先直等 GRACE，超时转 "\\n" 保活 ----------
        task = gw().asyncio.create_task(gw()._client.request(method, url, headers=headers, content=body))
        try:
            if not await _wait_first(request, task):
                raise asyncio.TimeoutError
            resp = task.result()
        except gw().asyncio.TimeoutError:
            gw()._stats["keepalive_nonstream"] += 1
            response = gw()._QuotaStream(
                gw()._newline_keepalive(
                    task, api_key, model, body, _kid, _kname, _t0,
                    zy_res=zy_res, protocol_name=protocol_name,
                ),
                reservation=zy_res, task=task,
                media_type="application/json",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "X-Gateway-Mode": "newline-keepalive",
                },
            )
            handed_off = True
            return response
        except _Disconnected:
            raise
        except Exception as exc:
            if not task.done():
                task.cancel()
            if zy_res is not None:
                gw().zy_db.get_store().release_quota_slot(zy_res, record_error=True)
                gw().zy_db.get_store().record_log(
                    key_id=_kid, key_name=_kname, discord_id=zy_res.discord_id,
                    protocol=protocol_name, model=model, bucket_id=zy_res.bucket_id,
                    status_code=502, duration_ms=(gw().time.time() - _t0) * 1000,
                    error_type="upstream_error", error_message=str(exc)[:200],
                    save_payload=False,
                    client_ua=zy_res.client_ua, client_ip=zy_res.client_ip, ua_flagged=zy_res.ua_flagged,
                )
            return gw()._oa_error(502, "网关连接上游失败，请稍后重试", "api_error")

        failure = _failure(resp)
        status = failure[0] if failure else 200
        out_body = resp.content
        if failure:
            localized = gw()._localize_error(out_body, status) or gw()._oa_error(status, failure[2], failure[1]).body
            if localized is not None:
                out_body = localized

        def settle():
            usage = None
            if not failure:
                usage = gw()._save_from_response(
                    api_key, model, resp, body, is_stream=False, content=out_body, zy_res=zy_res,
                )
            if is_gen_call and model:
                err_type, err_msg = failure[1:] if failure else ("", "")
                if zy_res is not None:
                    if failure:
                        gw().zy_db.get_store().release_quota_slot(zy_res, record_error=True)
                    else:
                        gw().zy_db.get_store().commit_quota_slot(zy_res)
                if zy_res is not None:
                    gw().zy_db.get_store().record_log(
                        key_id=_kid, key_name=_kname, discord_id=zy_res.discord_id,
                        protocol=protocol_name, model=model, bucket_id=zy_res.bucket_id,
                        status_code=status, duration_ms=(gw().time.time() - _t0) * 1000,
                        is_stream=False, usage=usage,
                        error_type=err_type, error_message=err_msg,
                        save_payload=zy_res.save_payload,
                        request_payload=body.decode("utf-8", "ignore") if zy_res.save_payload else None,
                        response_payload=out_body.decode("utf-8", "ignore") if zy_res.save_payload else None,
                        client_ua=zy_res.client_ua, client_ip=zy_res.client_ip, ua_flagged=zy_res.ua_flagged,
                    )
                gw().log_store.record(
                    key_id=_kid, key_name=_kname, model=model,
                    status=status,
                    duration_ms=(gw().time.time() - _t0) * 1000,
                    is_cache=False, is_stream=False,
                    error_type=err_type,
                    error_message=err_msg,
                    usage=usage,
                )

        out_headers = gw()._back_headers(resp)
        if out_body is not resp.content:
            out_headers["content-length"] = str(len(out_body))
        result = _DeliveredResponse(
            settle=settle, reservation=zy_res, content=out_body,
            status_code=status,
            headers=out_headers,
        )
        handed_off = True
        return result
    except _Disconnected:
        return Response(status_code=499)
    finally:
        if not handed_off:
            if zy_res is not None:
                gw().zy_db.get_store().release_quota_slot(zy_res)
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class _DeliveredResponse(Response):
    """Charge fast JSON replies only after the ASGI send succeeds."""

    def __init__(self, *, settle, reservation, **kwargs):
        super().__init__(**kwargs)
        self.settle = settle
        self.reservation = reservation

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
            self.settle()
        finally:
            if self.reservation is not None:
                gw().zy_db.get_store().release_quota_slot(self.reservation)


class _Disconnected(Exception):
    pass


async def _wait_first(request, future):
    # The request body has already been drained. Only one ASGI reader at a time.
    watcher = asyncio.create_task(request.receive())
    try:
        done, _ = await asyncio.wait((watcher, future), timeout=gw().GRACE,
                                     return_when=asyncio.FIRST_COMPLETED)
        if watcher in done and watcher.result()["type"] == "http.disconnect":
            raise _Disconnected
        return future in done
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def _failure(resp):
    if resp.status_code != 200 or gw().cache_store.extract_error(resp.content):
        return gw()._parse_upstream_error(resp.content, resp.status_code)
    if not gw()._has_output(resp.content):
        return 502, "empty_response", "Empty upstream response"
    return None


class _QuotaStream(StreamingResponse):
    """Own the reservation even when sending response headers fails."""

    def __init__(self, content, *, reservation, task=None, **kwargs):
        super().__init__(content, **kwargs)
        self.reservation = reservation
        self.task = task

    async def __call__(self, scope, receive, send):
        try:
            sender = asyncio.create_task(self.stream_response(send))
            watcher = asyncio.create_task(self.listen_for_disconnect(receive))
            try:
                done, _ = await asyncio.wait((sender, watcher), return_when=asyncio.FIRST_COMPLETED)
                if sender in done:
                    sender.result()
            finally:
                watcher.cancel()
                sender.cancel()
                if self.task is not None:
                    self.task.cancel()
                pending = [sender, watcher]
                if self.task is not None:
                    pending.append(self.task)
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                if self.task is not None and not self.task.done():
                    self.task.cancel()
                if self.reservation is not None:
                    gw().zy_db.get_store().release_quota_slot(self.reservation)


async def _newline_keepalive(
    task: "asyncio.Task[httpx.Response]", api_key: str, model: str, body: bytes,
    kid: str = "", kname: str = "", t0: float = 0.0, *, segmented: bool = False,
    zy_res: zy_db.QuotaReservation | None = None, protocol_name: str = "openai",
):
    """上游慢时用换行撑住连接，最后一次性补上完整 JSON，并顺手存缓存与日志。"""
    resp: httpx.Response | None = None
    usage: dict[str, int] | None = None
    fail = 0
    fail_type = "api_error"
    fail_msg = ""
    cancelled = False
    try:
        yield b"\n"
        while not (await asyncio.wait([task], timeout=gw().INTERVAL))[0]:
            gw()._stats["ping_sent"] += 1
            yield b"\n"
        resp = task.result()
        out = resp.content
        error = _failure(resp)
        if error:
            fail, fail_type, fail_msg = error
            out = gw()._localize_error(out, fail) or gw()._oa_error(fail, fail_msg, fail_type).body
        yield out
        if not error:
            usage = gw()._save_from_response(
                api_key, model, resp, body, is_stream=False, content=out, zy_res=zy_res,
            )
    except (gw().asyncio.CancelledError, GeneratorExit):
        cancelled = True
        task.cancel()
        raise
    except Exception as exc:  # noqa: BLE001
        fail = 502
        fail_msg = "网关连接上游失败，请稍后重试"
        payload = gw().json.dumps(
            {
                "error": {
                    "message": fail_msg,
                    "type": "api_error",
                    "code": 502,
                }
            },
            ensure_ascii=False,
        ).encode("utf-8")
        yield b"\n" + payload
    finally:
        if not task.done():
            task.cancel()
        if model:
            elapsed = ((gw().time.time() - t0) * 1000) if t0 else 0.0
            if cancelled:
                status, err_type = 499, "client_closed"
                err_msg = (
                    f"下游客户端在 {elapsed/1000:.0f}s 时主动断开（换行保活期间，"
                    f"上游尚未返回）。常见原因：客户端请求超时、用户手动停止。"
                )
            elif fail:
                status, err_type, err_msg = fail, fail_type, fail_msg
            elif resp is None:
                status, err_type, err_msg = 502, "api_error", "上游在连接结束前没有返回任何数据"
            else:
                status = resp.status_code
                err_type, err_msg = gw()._error_fields(status, resp.content)
            if zy_res is not None:
                if status == 200 and not cancelled and not fail:
                    gw().zy_db.get_store().commit_quota_slot(zy_res)
                else:
                    gw().zy_db.get_store().release_quota_slot(zy_res, record_error=(status >= 400 and status != 499))
                gw().zy_db.get_store().record_log(
                    key_id=kid, key_name=kname, discord_id=zy_res.discord_id,
                    protocol=protocol_name, model=model, bucket_id=zy_res.bucket_id,
                    status_code=status, duration_ms=elapsed, is_stream=False, usage=usage,
                    error_type=err_type, error_message=err_msg,
                    save_payload=zy_res.save_payload,
                    request_payload=body.decode("utf-8", "ignore") if zy_res.save_payload else None,
                    response_payload=(resp.content.decode("utf-8", "ignore") if (resp is not None and zy_res.save_payload) else None),
                    client_ua=zy_res.client_ua, client_ip=zy_res.client_ip, ua_flagged=zy_res.ua_flagged,
                )
            gw().log_store.record(
                key_id=kid, key_name=kname, model=model,
                status=status,
                duration_ms=elapsed,
                is_cache=False, is_stream=False,
                error_type=err_type,
                error_message=err_msg,
                usage=usage,
            )


class _Events:
    def __init__(self):
        self.first = asyncio.get_running_loop().create_future()
        self.queue = asyncio.Queue()
        self.buffer = bytearray()
        self.http_status = None

    def put(self, block=None, error=None):
        if not self.first.done():
            self.first.set_result(error)
        self.queue.put_nowait((block, error))

    def feed(self, chunk):
        self.buffer.extend(chunk)
        while match := gw().re.search(rb"\r?\n\r?\n", self.buffer):
            end = match.end()
            self.put(bytes(self.buffer[:end]))
            del self.buffer[:end]

    async def read(self, method, url, headers, body, unwrapper=None):
        try:
            async with gw()._client.stream(method, url, headers=headers, content=body) as resp:
                if resp.status_code != 200:
                    # A slow error body must not turn known error headers into HTTP 200.
                    self.http_status = resp.status_code
                    try:
                        raw = await resp.aread()
                    except Exception:
                        raw = b""
                    self.put(error=gw()._parse_upstream_error(raw, resp.status_code))
                    return
                async for chunk in resp.aiter_bytes():
                    self.feed((unwrapper.feed(chunk) if unwrapper else chunk) or b"")
                if unwrapper:
                    self.feed(unwrapper.finish() or b"")
            # A partial tail must be reported in-band, even if it was the only frame.
            if self.buffer.strip():
                if not self.first.done():
                    self.first.set_result(None)
                self.put(error=(502, "api_error", "Truncated upstream SSE event"))
            else:
                self.put()
        except Exception:
            if self.buffer.strip() and not self.first.done():
                self.first.set_result(None)
            self.put(error=(502, "api_error", "Upstream stream interrupted"))


async def _sse_with_ping(
    method: str, url: str, headers: dict[str, str], body: bytes,
    api_key: str, model: str, kid="", kname="", t0=0.0, unwrapper=None,
    zy_res=None, protocol_name="openai", *, source=None, rt=None, delayed=False,
):
    if source is None:
        source = _Events()
        rt = asyncio.create_task(source.read(method, url, headers, body, unwrapper))
    collected = bytearray()
    pending_done = None
    outcome = None
    try:
        if delayed and not source.buffer:
            yield b": ping\n\n"
        while True:
            try:
                block, error = await asyncio.wait_for(source.queue.get(), gw().INTERVAL)
            except asyncio.TimeoutError:
                if not source.buffer:
                    gw()._stats["ping_sent"] += 1
                    yield b": ping\n\n"
                continue
            if block is None:
                break
            collected.extend(block)
            if block.strip() in (b"data: [DONE]", b"data:[DONE]"):
                pending_done = block
            else:
                yield block
        outcome = gw()._stream_outcome(bytes(collected))
        if outcome["kind"] == "empty" and protocol_name == "gemini" and gw()._has_output(bytes(collected)):
            outcome.update(kind="ok", status=200, type="", msg="")
        if error or outcome["kind"] == "empty":
            code, kind, msg = error or (
                502, "empty_response" if pending_done else "api_error", outcome["msg"]
            )
            outcome.update(kind="error", status=code, type=kind, msg=msg)
            frame = gw().json.dumps({"error": {"message": msg, "type": kind, "code": code}}, ensure_ascii=False)
            yield b"data: " + frame.encode() + b"\n\n"
        if pending_done or outcome["kind"] != "ok":
            yield pending_done or b"data: [DONE]\n\n"
    except (asyncio.CancelledError, GeneratorExit):
        outcome = None
        raise
    finally:
        rt.cancel()
        if model:
            elapsed = ((gw().time.time() - t0) * 1000) if t0 else 0
            if outcome is None:
                outcome = dict(kind="cancelled", status=499, type="client_closed", msg="Client disconnected")
            gw().log_store.record(
                key_id=kid, key_name=kname, model=model,
                status=outcome["status"],
                duration_ms=elapsed,
                is_cache=False, is_stream=True,
                error_type=outcome["type"],
                error_message=outcome["msg"],
                usage=outcome.get("usage"),
            )
            if zy_res is not None:
                stream_ok = outcome["kind"] == "ok"
                if stream_ok:
                    gw().zy_db.get_store().commit_quota_slot(zy_res)
                else:
                    gw().zy_db.get_store().release_quota_slot(
                        zy_res, record_error=(outcome["kind"] in ("error", "empty"))
                    )
                gw().zy_db.get_store().record_log(
                    key_id=kid, key_name=kname, discord_id=zy_res.discord_id,
                    protocol=protocol_name, model=model, bucket_id=zy_res.bucket_id,
                    status_code=200 if stream_ok else int(outcome["status"]),
                    duration_ms=elapsed, is_stream=True, usage=outcome.get("usage"),
                    error_type="" if stream_ok else outcome["type"],
                    error_message="" if stream_ok else outcome["msg"],
                    save_payload=zy_res.save_payload,
                    request_payload=body.decode("utf-8", "ignore") if zy_res.save_payload else None,
                    response_payload=bytes(collected).decode("utf-8", "ignore") if zy_res.save_payload else None,
                    client_ua=zy_res.client_ua, client_ip=zy_res.client_ip, ua_flagged=zy_res.ua_flagged,
                )
            elif outcome["kind"] == "ok":
                gw().quota_store.consume(api_key, model)
            if outcome["kind"] == "ok":
                allow_cache = True if zy_res is None else bool(zy_res.save_payload)
                if outcome["text"] and allow_cache:
                    try:
                        gw().cache_store.save(
                            api_key, gw()._cache_model_name(model), outcome["text"],
                            finish_reason=outcome["finish"],
                            usage=outcome.get("usage"),
                            request_hash=gw().cache_store.request_hash(body),
                            is_stream=True,
                        )
                        gw()._stats["cache_saved"] += 1
                    except Exception:
                        pass
