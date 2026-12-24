from __future__ import annotations

import asyncio
import tempfile
from typing import Any

import httpx
from starlette.requests import ClientDisconnect
from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from .facade import gw

# Keep postponed annotations resolvable by typing.get_type_hints.
zy_db = gw().zy_db

__all__ = (
    'proxy', '_QuotaStream', '_sse_with_ping',
)


async def proxy(request: Request, path: str) -> Response:
    # Registered gateway routes run first. Unmatched internal paths never need an upstream.
    if path.strip("/") in {"admin-legacy", "my", "quota", "logs", "slug"} or path.startswith("__zy/") or (
        path.startswith(("admin/", "upstream/")) and not gw()._is_admin_entry(request)
    ):
        return gw().admin_auth.missing()
    gw()._stats["requests"] += 1

    try:
        body = await request.body()
    except ClientDisconnect:
        return Response(status_code=499)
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

    assert gw()._client is not None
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
    if method != "OPTIONS" and is_api_route:
        _zkey, _ = await gw()._verify_any_key(api_key)
        if _zkey is None:
            reason, message = gw().zy_db.get_store().invalid_key_error(api_key)
            return gw()._oa_error(401, message, reason)

    _allow_search = bool((_zkey or {}).get("allow_web_search", True))
    if is_gen_call and body and not _allow_search:
        body = gw()._strip_search_tools_from_body(body)

    headers = gw()._upstream_headers(headers)
    model = (gw()._model_of(body) if is_chat else gemini_model.strip()) if is_gen_call else ""
    if _zkey is not None:
        headers["X-Egg-Discord-Id"] = str(_zkey["discord_id"])
        if gw().zy_db.get_store().is_admin_discord(_zkey["discord_id"]):
            headers["X-Egg-Is-Admin"] = "1"
        if is_gen_call and not model:
            return gw()._oa_error(400, "请指定模型。", "invalid_request_error")
    if gw().is_retired_ai_studio_model(model) or (
        _zkey is not None
        and gw().is_google_family_model(model)
        and gw().zy_resolve_bucket(model, gw().zy_db.get_store().list_buckets()) == "other"
    ):
        return gw()._oa_error(400, gw().MODEL_RETIRED_MESSAGE, "model_retired")
    protocol_name = "gemini" if is_gemini_gen else "openai"

    # ---------- 非对话生成路径（如 GET /v1beta/models 等）：纯透传 ----------
    _req_client_ua = request.headers.get("user-agent", "")
    _req_client_ip = gw()._client_ip(request)
    if not is_gen_call or (is_chat and model == "查询额度"):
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
    if not is_gen_call:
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
        q_resp = await gw()._serve_quota_query_model(api_key, _zkey, wants_stream)
        gw().log_store.record(
            key_id=_kid, key_name=_kname, model=model,
            status=200, duration_ms=(gw().time.time() - _t0) * 1000,
            is_cache=True, is_stream=wants_stream,
        )
        return q_resp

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
    # ---------- 虚拟缓存模型：<model>-缓存 直接回放，不打上游 ----------
    if is_chat and model:
        base = gw()._cache_base_model(model)
        if base is not None:
            gw().zy_db.get_store().release_quota_slot(zy_res)
            cached_resp = await gw()._serve_cached_model(api_key, base, model, wants_stream)
            gw().log_store.record(
                key_id=_kid, key_name=_kname, model=model,
                status=cached_resp.status_code,
                duration_ms=(gw().time.time() - _t0) * 1000,
                is_cache=True, is_stream=wants_stream,
                error_type="" if cached_resp.status_code == 200 else "invalid_request_error",
            )
            return cached_resp

    # ---------- 缓存重放（显式 arm，一次性；校验饭票后释放预占） ----------
    if is_chat and not wants_stream:
        replay = gw().cache_store.take(api_key, model)
        if replay:
            gw().zy_db.get_store().release_quota_slot(zy_res)
            gw()._stats["cache_replay"] += 1
            gw().log_store.record(
                key_id=_kid, key_name=_kname, model=model,
                status=200, duration_ms=(gw().time.time() - _t0) * 1000,
                is_cache=True, is_stream=False,
            )
            return gw()._cache_replay_response(model, replay)

    # ---------- 流式：透传 + SSE 注释心跳 + 收集正文 ----------
    handed_off = False
    task = None
    spool = None
    try:
        if wants_stream:
            gw()._stats["keepalive_stream"] += 1
            source = _Events()
            task = asyncio.create_task(source.read(method, url, headers, body))
            ready = await _wait_first(request, source.first, timeout=gw().GRACE)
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

        spool = tempfile.SpooledTemporaryFile(max_size=65536)

        async def receive_reply():
            client = gw()._client
            if not isinstance(client, httpx.AsyncClient):
                reply = await client.request(method, url, headers=headers, content=body)
                spool.write(reply.content)
                return reply
            async with client.stream(method, url, headers=headers, content=body) as reply:
                async for chunk in reply.aiter_bytes(65536):
                    spool.write(chunk)
                return reply

        task = asyncio.create_task(receive_reply())
        try:
            await _wait_first(request, task)
            resp = task.result()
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

        spool.seek(0)
        out_body = spool.read()
        failure = _failure(resp, out_body)
        status = failure[0] if failure else resp.status_code
        if failure:
            localized = gw()._localize_error(out_body, status) or gw()._oa_error(status, failure[2], failure[1]).body
            if localized is not None:
                spool.seek(0)
                spool.truncate()
                spool.write(localized)
        del out_body

        def settle():
            spool.seek(0)
            out_body = spool.read()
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
        out_headers.pop("content-encoding", None)
        out_headers["content-length"] = str(spool.seek(0, 2))
        result = _DeliveredResponse(
            settle=settle, reservation=zy_res, spool=spool,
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
            if spool is not None:
                spool.close()


class _DeliveredResponse(Response):
    """Charge fast JSON replies only after the ASGI send succeeds."""

    def __init__(self, *, settle, reservation, spool, **kwargs):
        self.spool = spool
        super().__init__(**kwargs)
        self.settle = settle
        self.reservation = reservation

    async def __call__(self, scope, receive, send):
        try:
            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            self.spool.seek(0)
            while chunk := self.spool.read(65536):
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            self.settle()
        finally:
            self.spool.close()
            if self.reservation is not None:
                gw().zy_db.get_store().release_quota_slot(self.reservation)


class _Disconnected(Exception):
    pass


async def _wait_first(request, future, *, timeout=None):
    # The request body has already been drained. Only one ASGI reader at a time.
    watcher = asyncio.create_task(request.receive())
    try:
        done, _ = await asyncio.wait((watcher, future), timeout=timeout,
                                     return_when=asyncio.FIRST_COMPLETED)
        if watcher in done and watcher.result()["type"] == "http.disconnect":
            raise _Disconnected
        return future in done
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def _failure(resp, payload):
    if resp.status_code != 200 or gw().cache_store.extract_error(payload):
        return gw()._parse_upstream_error(payload, resp.status_code)
    if not gw()._has_output(payload):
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


class _Events:
    def __init__(self):
        self.first = asyncio.get_running_loop().create_future()
        self.queue = asyncio.Queue(maxsize=16)
        self.buffer = bytearray()
        self.http_status = None

    async def put(self, block=None, error=None):
        if not self.first.done():
            self.first.set_result(error)
        await self.queue.put((block, error))

    async def feed(self, chunk):
        self.buffer.extend(chunk)
        while match := gw().re.search(rb"\r?\n\r?\n", self.buffer):
            end = match.end()
            await self.put(bytes(self.buffer[:end]))
            del self.buffer[:end]
        if len(self.buffer) > 8 * 1024 * 1024:
            raise ValueError("SSE frame exceeds limit")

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
                    await self.put(error=gw()._parse_upstream_error(raw, resp.status_code))
                    return
                async for chunk in resp.aiter_bytes():
                    await self.feed((unwrapper.feed(chunk) if unwrapper else chunk) or b"")
                if unwrapper:
                    await self.feed(unwrapper.finish() or b"")
            # A partial tail must be reported in-band, even if it was the only frame.
            if self.buffer.strip():
                if not self.first.done():
                    self.first.set_result(None)
                await self.put(error=(502, "api_error", "Truncated upstream SSE event"))
            else:
                await self.put()
        except Exception:
            if self.buffer.strip() and not self.first.done():
                self.first.set_result(None)
            await self.put(error=(502, "api_error", "Upstream stream interrupted"))


async def _sse_with_ping(
    method: str, url: str, headers: dict[str, str], body: bytes,
    api_key: str, model: str, kid="", kname="", t0=0.0, unwrapper=None,
    zy_res=None, protocol_name="openai", *, source=None, rt=None, delayed=False,
):
    if source is None:
        source = _Events()
        rt = asyncio.create_task(source.read(method, url, headers, body, unwrapper))
    stats = gw()._stream_outcome(b"")
    payload = tempfile.SpooledTemporaryFile(max_size=65536)
    text = tempfile.SpooledTemporaryFile(max_size=65536, mode="w+", encoding="utf8")
    save = zy_res is None or zy_res.save_payload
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
            frame = gw()._stream_outcome(block)
            if save and frame["text"] and text.tell() < 800000:
                text.write(frame["text"])
            if zy_res and save and payload.tell() < 262144:
                payload.write(block[:262144 - payload.tell()])
            if frame["kind"] == "empty" and protocol_name == "gemini" and gw()._has_output(block):
                frame.update(kind="ok", status=200, type="", msg="")
            if stats["kind"] != "error" and frame["kind"] != "empty":
                for key in ("kind", "status", "type", "msg"):
                    stats[key] = frame[key]
            for key in ("usage", "finish"):
                stats[key] = frame.get(key) or stats.get(key)
            if block.strip() in (b"data: [DONE]", b"data:[DONE]"):
                pending_done = block
            else:
                yield block
        outcome = stats
        text.seek(0)
        outcome["text"] = text.read(200000)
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
        text.close()
        payload.seek(0)
        logged = payload.read().decode("utf8", "ignore")[:65536]
        payload.close()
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
                    response_payload=logged if zy_res.save_payload else None,
                    client_ua=zy_res.client_ua, client_ip=zy_res.client_ip, ua_flagged=zy_res.ua_flagged,
                )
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
