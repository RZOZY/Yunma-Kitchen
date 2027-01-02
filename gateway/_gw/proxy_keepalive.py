from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import tempfile
import uuid
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from gateway.zy.lease_rpc import await_settlement
from gateway.zy.mihomo_mgr import forwarding_blocked
from gateway.zy._db.capacity import pool_version_advanced
from gateway.zy.token_estimator import governed_model, request_budget

from .facade import gw
from .upstream_meta import UpstreamMeta, _include_separate_reasoning

__all__ = ('_QuotaStream', '_sse_with_ping', 'proxy')
_EGRESS_ERROR = (503, "egress_blocked", "台湾出口暂不可用，请稍后重试。")


async def proxy(request: Request, path: str) -> Response:
    if gw()._shutting_down and path.lstrip("/").startswith("v1"):
        return gw()._drain_response()
    # Registered gateway routes run first. Unmatched internal paths never need an upstream.
    if path.lstrip("/").startswith("upstream") and gw().edge_check.is_public_host(request):
        return gw().admin_auth.missing()
    if path.strip("/") in {"admin-legacy", "my", "quota", "logs", "slug"} or path.startswith("__zy/") or (
        path.startswith(("admin/", "upstream/")) and not gw()._is_admin_entry(request)
    ):
        return gw().admin_auth.missing()
    gw()._stats["requests"] += 1

    try:
        body = await request.body()
    except ClientDisconnect:
        return Response(status_code=499, headers=gw().admin_auth.NO_STORE)
    headers = {k: v for k, v in gw()._fwd_headers(request).items() if k.lower() != "x-zy-lease-id"}
    url = gw()._target(path, request)
    method = request.method

    normalized = path.rstrip("/")
    is_chat = method == "POST" and normalized == "v1/chat/completions"
    is_gemini_gen, is_gemini_stream, gemini_model = gw()._parse_gemini_route(normalized)
    is_gen_call = is_chat or (method == "POST" and is_gemini_gen)
    is_api_route = normalized in ("v1", "v1beta") or normalized.startswith(("v1/", "v1beta/"))

    host = gw()._host_of(request)
    slug = gw()._slug_of(host)
    if slug and slug != gw().ADMIN_SLUG:
        allowed = gw()._allowed_slug()
        if allowed and slug != allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
        _slug_ok = is_api_route or normalized in ("", "portal", "my") or normalized.startswith(
            ("auth/discord/", "api/portal/"))
        if method != "OPTIONS" and not _slug_ok:
            return gw()._slug_reject("该地址只提供公益门户与 API 服务。")

    reject = gw()._quick_guard(host, method, normalized, request)
    if reject is not None:
        return reject

    if not (is_api_route or is_gen_call):
        if gw()._is_admin_entry(request) and method in ("GET", "HEAD") and normalized == "":
            if gw()._admin_cookie_ok(request):
                return gw().RedirectResponse(url="/admin", status_code=302, headers={"Cache-Control": "no-store"})
            return gw().RedirectResponse(url="/login", status_code=302, headers={"Cache-Control": "no-store"})
        return gw().JSONResponse({"error": "not found"}, status_code=404)

    if is_gemini_gen and not gemini_model:
        return gw()._oa_error(400, "请指定有效的 models/{model} 路径。", "invalid_request_error")
    count_model = ""
    if not is_gen_call and method != "OPTIONS":
        count = re.fullmatch(r"(?:v1/)?v1beta/models/([^/:]+):countTokens", normalized)
        if method == "POST" and count:
            count_model = count.group(1).strip()
            if not count_model:
                return gw()._oa_error(400, "请指定模型。", "invalid_request_error")
        elif not (method in ("GET", "HEAD") and re.fullmatch(r"(?:v1|v1beta)/models(?:/[^/:]+)?", normalized)):
            return gw()._oa_error(400, "不支持的 API 端点。", "unsupported_endpoint")

    wants_stream = is_gemini_stream
    if is_chat and body:
        with gw().contextlib.suppress(ValueError, RecursionError):
            parsed = gw().json.loads(body)
            if isinstance(parsed, dict):
                raw_model = parsed.get("model")
                if isinstance(raw_model, str) and raw_model != raw_model.strip():
                    parsed["model"] = raw_model.strip()
                    body = gw().json.dumps(parsed, ensure_ascii=False).encode("utf-8")
                wants_stream = bool(parsed.get("stream"))

    store = gw().zy_db.get_store()
    api_key = gw()._api_key(request)
    _zkey: dict[str, Any] | None = None
    discord_id, is_admin = "", False
    if method != "OPTIONS":
        _zkey, _ = await gw()._verify_any_key(api_key)
        if _zkey is None:
            reason, message = store.invalid_key_error(api_key)
            return gw()._oa_error(401, message, reason)
        discord_id = str(_zkey["discord_id"] or "")
        is_admin = store.is_admin_discord(_zkey["discord_id"])

    model = gw()._model_of(body) if is_chat else (gemini_model if is_gen_call else count_model)
    if is_gen_call and not model:
        return gw()._oa_error(400, "请指定模型。", "invalid_request_error")
    if gw().is_retired_ai_studio_model(model) or (
        (count_model or gw().is_google_family_model(model))
        and gw().zy_resolve_bucket(model, store.list_buckets()) == "other"
    ):
        return gw()._oa_error(400, gw().MODEL_RETIRED_MESSAGE, "model_retired")
    if is_chat and body:
        governed = getattr(gw().zy_db, "governed_model", governed_model)
        if gw().FORCE_THINKING and not is_admin and not governed(model):
            body = gw()._rewrite_thinking(body)
        if wants_stream:
            body = gw()._ensure_stream_usage(body)
    if is_gen_call and body and _zkey and not _zkey.get("allow_web_search", True):
        body = gw()._strip_search_tools_from_body(body)

    headers = gw()._upstream_headers(
        headers, method=method, target_path=httpx.URL(url).path, discord_id=discord_id, is_admin=is_admin,
    )
    protocol_name = "gemini" if is_gemini_gen else "openai"

    _req_client_ua = request.headers.get("user-agent", "")
    _req_client_ip = gw()._client_ip(request)
    if _zkey is not None and (not is_gen_call or (is_chat and model == "查询额度")):
        _ok_acc, _acc_code, _acc_type, _acc_msg, _zp = store.check_non_gen_key_access(
            _zkey, client_ua=_req_client_ua, client_ip=_req_client_ip,
        )
        if not _ok_acc:
            return gw()._oa_error(_acc_code, _acc_msg, _acc_type)
        if count_model and forwarding_blocked(store):
            code, kind, message = _EGRESS_ERROR
            return gw()._oa_error(code, message, kind)
        if count_model and not is_admin:
            allowed, _, retry_after = store.check_non_gen_rpm(_zp)
            if not allowed:
                return gw()._oa_error(
                    429, f"请求过于频繁，请 {retry_after} 秒后重试。", "rpm_limit_exceeded",
                    extra_headers={"Retry-After": str(retry_after)},
                )
        gw().zy_discord_auth.maybe_schedule_background_reverify(
            client=gw()._client, store=store, discord_id=_zkey.get("discord_id"),
        )
    if not is_gen_call:
        gw()._stats["passthrough"] += 1
        try:
            resp = await gw()._client.request(method, url, headers=headers, content=body)
        except Exception:  # noqa: BLE001 - translate upstream client failures
            return gw()._oa_error(502, "网关连接上游失败，请稍后重试", "api_error")
        if pool_version_advanced(store, getattr(resp, "headers", None) or {}) or resp.status_code == 429:
            store.refresh_after_429()
        return gw().Response(content=resp.content, status_code=resp.status_code, headers=gw()._back_headers(resp))

    _t0 = gw().time.time()
    assert _zkey is not None
    _kid, _kname = str(_zkey["key_id"]), str(_zkey["name"])

    if is_chat and model == "查询额度":
        q_resp = await gw()._serve_quota_query_model(api_key, _zkey, wants_stream)
        gw().log_store.record(
            key_id=_kid, key_name=_kname, model=model, status=200,
            duration_ms=(gw().time.time() - _t0) * 1000, is_cache=True, is_stream=wants_stream,
        )
        return q_resp

    if gw()._shutting_down:
        return gw()._drain_response()
    if forwarding_blocked(store):
        code, kind, message = _EGRESS_ERROR
        return gw()._oa_error(code, message, kind)
    # The primary may already have inserted the lease while replication is awaiting an ACK.
    op = object()
    lease_id = uuid.uuid4().hex
    gw()._inflight_ops[op] = lease_id
    settlement = None
    try:
        dec = await store.peer.reserve_request(
            api_key, model, lease_id=lease_id, client_ua=_req_client_ua, client_ip=_req_client_ip,
            request_body=body, protocol=protocol_name,
        )
        if dec.allowed:
            zy_res = dec.reservation
            headers["X-Zy-Lease-Id"] = zy_res.lease_id
            gw()._inflight_ops[op] = zy_res.lease_id
            settlement = _ProxySettlement(store, zy_res, model, _kid, _kname, _t0, body, protocol_name,
                                          wants_stream, op=op)
    finally:
        if settlement is None:
            gw()._inflight_ops.pop(op, None)
    if not dec.allowed:
        extra_hdrs: dict[str, str] = {}
        if dec.retry_after > 0:
            extra_hdrs["Retry-After"] = str(dec.retry_after)
        if dec.limit != gw().zy_db.UNLIMITED:
            extra_hdrs["X-Gateway-Quota-Used"] = str(dec.used)
            extra_hdrs["X-Gateway-Quota-Limit"] = str(dec.limit)
        store.record_log(
            key_id=_kid, key_name=_kname, discord_id=_zkey.get("discord_id"),
            protocol=protocol_name, model=model, bucket_id=dec.bucket_id,
            status_code=dec.status_code, duration_ms=(gw().time.time() - _t0) * 1000,
            is_stream=wants_stream, error_type=dec.error_type, error_message=dec.message,
            save_payload=False, client_ua=gw().zy_db.normalize_ua(_req_client_ua),
            client_ip=_req_client_ip, ua_flagged=dec.ua_flagged,
            est_input_tokens=request_budget(body, protocol_name)[0], ticket_cost=0,
        )
        return gw()._oa_error(dec.status_code, dec.message, dec.error_type or "rate_limit_error",
                              extra_headers=extra_hdrs or None)
    handed_off = False
    task = spool = None
    try:
        with gw().contextlib.suppress(Exception):
            gw().zy_discord_auth.maybe_schedule_background_reverify(
                client=gw()._client, store=store, discord_id=_zkey.get("discord_id"),
            )
        if is_chat and model:
            base = gw()._cache_base_model(model)
            if base is not None:
                await settlement.settle_once(200, cached=True)
                cached_resp = await gw()._serve_cached_model(api_key, base, model, wants_stream)
                gw().log_store.record(
                    key_id=_kid, key_name=_kname, model=model, status=cached_resp.status_code,
                    duration_ms=(gw().time.time() - _t0) * 1000, is_cache=True, is_stream=wants_stream,
                    error_type="" if cached_resp.status_code == 200 else "invalid_request_error",
                )
                return cached_resp

        if is_chat and not wants_stream:
            replay = gw().cache_store.take(api_key, model)
            if replay:
                await settlement.settle_once(200, cached=True)
                gw()._stats["cache_replay"] += 1
                gw().log_store.record(
                    key_id=_kid, key_name=_kname, model=model, status=200,
                    duration_ms=(gw().time.time() - _t0) * 1000, is_cache=True, is_stream=False,
                )
                return gw()._cache_replay_response(model, replay)

        if wants_stream:
            gw()._stats["keepalive_stream"] += 1
            source = _Events(settlement)
            task = asyncio.create_task(source.read(method, url, headers, body))
            ready = await _wait_first(request, source.first, timeout=gw().GRACE)
            early_error = source.first.result() if ready else None
            if not ready and source.http_status is not None:
                early_error = gw()._parse_upstream_error(b"", source.http_status)
            if early_error:
                code, kind, message = early_error
                await settlement.settle_once(code, kind, message)
                return gw()._oa_error(code, message, kind)
            response = gw()._QuotaStream(
                gw()._sse_with_ping(
                    method, url, headers, body, api_key, model, _kid, _kname, _t0,
                    source=source, rt=task, delayed=not ready,
                    zy_res=zy_res, protocol_name=protocol_name,
                ),
                settlement=settlement, api_key=api_key, task=task,
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Gateway-Mode": "sse-ping"},
            )
            handed_off = True
            return response

        spool = tempfile.SpooledTemporaryFile(max_size=65536)  # noqa: SIM115 - handed to _DeliveredResponse

        async def receive_reply():
            if forwarding_blocked(store):
                return None, _EGRESS_ERROR
            client = gw()._client
            settlement.mark_forwarded()
            if isinstance(client, httpx.AsyncClient):
                async with client.stream(method, url, headers=headers, content=body) as reply:
                    settlement.observe_response(reply)
                    async for chunk in reply.aiter_bytes(65536):
                        spool.write(chunk)
                    failure = settlement.observe_reply(reply, spool)
            else:
                reply = await client.request(method, url, headers=headers, content=body)
                settlement.observe_response(reply)
                spool.write(reply.content)
                failure = settlement.observe_reply(reply, spool)
            return reply, failure

        task = asyncio.create_task(receive_reply())
        try:
            await _wait_first(request, task)
            resp, failure = task.result()
            if resp is None:
                await settlement.settle_once(*failure)
                return gw()._oa_error(failure[0], failure[2], failure[1])
        except _Disconnected:
            raise
        except Exception as exc:  # noqa: BLE001 - settle even on a custom transport failure
            settlement.saw_upstream_error = True
            await settlement.settle_once(502, "upstream_error", str(exc)[:200])
            return gw()._oa_error(502, "网关连接上游失败，请稍后重试", "api_error")

        status = failure[0] if failure else resp.status_code
        if failure:
            spool.seek(0)
            localized = gw()._localize_error(spool.read(), status) or gw()._oa_error(status, failure[2], failure[1]).body
            spool.seek(0)
            spool.truncate()
            spool.write(localized)

        out_headers = gw()._back_headers(resp)
        out_headers.pop("content-encoding", None)
        out_headers["content-length"] = str(spool.seek(0, 2))
        result = _DeliveredResponse(
            settlement=settlement, spool=spool, failure=failure, api_key=api_key,
            status_code=status, headers=out_headers,
        )
        handed_off = True
        return result
    except _Disconnected:
        return Response(status_code=499, headers=gw().admin_auth.NO_STORE)
    finally:
        if not handed_off:
            try:
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            finally:
                try:
                    if spool is not None:
                        spool.close()
                finally:
                    await settlement.settle_once()


def _part_bytes(part):
    if not isinstance(part, dict):
        return 0
    size = 0
    for key in _TEXT_KEYS:
        value = part.get(key)
        if isinstance(value, str) and value.strip():
            size += len(value.encode("utf-8", "replace"))
        elif isinstance(value, list):
            size += sum(_part_bytes(item) for item in value)
    for key in _MEDIA_KEYS:
        if value := part.get(key):
            size += len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))
    return size


_WS_RE = re.compile(r"[ \t\r\n]*")
_TEXT_KEYS = ("text", "content", "reasoning_content", "reasoning", "thinking")
_MEDIA_KEYS = (
    "tool_calls", "function_call", "functionCall", "inlineData", "inline_data",
    "executableCode", "executable_code", "codeExecutionResult", "code_execution_result",
    "audio", "image_url", "images",
)


def _first_non_ws_end(text: str, pos: int) -> int | None:
    i, n = pos + 1, len(text)
    while i < n and text[i] != '"':
        if text[i] == "\\":
            if i + 1 >= n:
                return None
            esc = text[i + 1]
            if esc == "u" and i + 6 <= n:
                code, end = int(text[i + 2:i + 6], 16), i + 6
                if 0xD800 <= code <= 0xDBFF and end + 6 <= n and text[end:end + 2] == "\\u":
                    return end + 6
                if not chr(code).isspace():
                    return end
                i = end
                continue
            if esc in ("n", "r", "t", "f"):
                i += 2
                continue
            return i + 2
        if not text[i].isspace():
            return i + 1
        i += 1
    return None


def _json_dict_spans(text: str, pos: int, dec: json.JSONDecoder) -> dict[str, tuple[int, int]]:
    pos = _WS_RE.match(text, pos).end()
    if pos >= len(text) or text[pos] != "{":
        return {}
    pos, spans = _WS_RE.match(text, pos + 1).end(), {}
    while pos < len(text) and text[pos] != "}":
        key, pos = dec.raw_decode(text, _WS_RE.match(text, pos).end())
        start = _WS_RE.match(text, _WS_RE.match(text, pos).end() + 1).end()
        _, end = dec.raw_decode(text, start)
        spans[key] = (start, end)
        pos = _WS_RE.match(text, end).end()
        if pos < len(text) and text[pos] == ",":
            pos += 1
    return spans


def _json_list_spans(text: str, pos: int, dec: json.JSONDecoder) -> list[tuple[int, int]]:
    pos = _WS_RE.match(text, pos).end()
    if pos >= len(text) or text[pos] != "[":
        return []
    pos, items = _WS_RE.match(text, pos + 1).end(), []
    while pos < len(text) and text[pos] != "]":
        start = _WS_RE.match(text, pos).end()
        _, end = dec.raw_decode(text, start)
        items.append((start, end))
        pos = _WS_RE.match(text, end).end()
        if pos < len(text) and text[pos] == ",":
            pos += 1
    return items


def _media_first_end(text: str, start: int, end: int, dec: json.JSONDecoder) -> int:
    if text[start] == "[":
        for item_s, item_e in _json_list_spans(text, start, dec):
            if dec.raw_decode(text, item_s)[0]:
                return _media_first_end(text, item_s, item_e, dec)
    elif text[start] == "{":
        for val_s, val_e in _json_dict_spans(text, start, dec).values():
            if dec.raw_decode(text, val_s)[0]:
                return _media_first_end(text, val_s, val_e, dec)
    elif text[start] == '"':
        if (hit := _first_non_ws_end(text, start)) is not None:
            return hit
    return end


def _meaningful_byte_offset(payload: bytes) -> int:
    """Return byte offset in payload where the first meaningful generated content ends."""
    bom = 3 if payload.startswith(b"\xef\xbb\xbf") else 0
    text, dec, hits = payload[bom:].decode("utf-8", "replace"), json.JSONDecoder(), []

    def scan_part(pos: int) -> None:
        part = _json_dict_spans(text, pos, dec)
        for key in _TEXT_KEYS:
            if key not in part:
                continue
            s, _ = part[key]
            if text[s] == '"':
                if (hit := _first_non_ws_end(text, s)) is not None:
                    hits.append(hit)
            elif text[s] == "[":
                for item_s, _ in _json_list_spans(text, s, dec):
                    scan_part(item_s)
        for key in _MEDIA_KEYS:
            if key in part:
                s, e = part[key]
                if dec.raw_decode(text, s)[0]:
                    hits.append(_media_first_end(text, s, e, dec))

    try:
        top = _json_dict_spans(text, 0, dec)
        if "choices" in top:
            for c_s, _ in _json_list_spans(text, top["choices"][0], dec):
                choice = _json_dict_spans(text, c_s, dec)
                target = c_s
                for field in ("delta", "message"):
                    if field in choice and dec.raw_decode(text, choice[field][0])[0]:
                        target = choice[field][0]
                        break
                scan_part(target)
        if "candidates" in top:
            for cand_s, _ in _json_list_spans(text, top["candidates"][0], dec):
                cand = _json_dict_spans(text, cand_s, dec)
                if "content" in cand:
                    content = _json_dict_spans(text, cand["content"][0], dec)
                    if "parts" in content:
                        for p_s, _ in _json_list_spans(text, content["parts"][0], dec):
                            scan_part(p_s)
    except (ValueError, RecursionError):
        return len(payload)
    return (bom + len(text[:min(hits)].encode("utf-8"))) if hits else len(payload)


def _observe_generation(payload, usage, *, sse=False, strip_bom: bool = True):
    """Count generated bytes and complete normalized usage in one pass."""
    size = 0
    if not sse:
        try:
            objs = [json.loads(payload.decode("utf-8-sig" if strip_bom else "utf-8"))]
        except (ValueError, TypeError, RecursionError):
            sse = True
    if sse:
        objs = gw().cache_store._iter_sse_json(payload.decode("utf-8", "replace"), strip_bom=strip_bom)
    for obj in objs:
        if not isinstance(obj, dict):
            continue
        try:
            for choice in obj.get("choices") or []:
                size += _part_bytes(choice.get("delta") or choice.get("message") or choice)
            for candidate in obj.get("candidates") or []:
                for part in (candidate.get("content") or {}).get("parts") or []:
                    size += _part_bytes(part)
            _include_separate_reasoning(obj.get("usage"), usage)
        except (ValueError, TypeError, AttributeError, RecursionError):
            continue
    return size


class _ProxySettlement:
    """Keep upstream observations separate from successful ASGI writes."""

    def __init__(self, store, zy_res, model, kid, kname, t0, body, protocol, stream, *, op=None):
        self.store, self.zy_res, self.op = store, zy_res, op
        self.model, self.kid, self.kname = model, kid, kname
        self.t0, self.body = t0, body
        self.protocol, self.stream = protocol, stream
        self.upstream = UpstreamMeta()
        self.client_received_meaningful_output = False
        self.meaningful_output_bytes = 0
        self.saw_upstream_error = self.stream_interrupted = False
        self.usage = None
        self.pending_output_bytes = self.meaningful_offset = 0
        self.payload = bytearray()
        self.stream_result = None
        self.cache_reply = None
        self._refreshed = False
        self._task = self._complete_tail = None

    def begin_tail(self, api_key):
        # SSE [DONE] and the final ASGI frame share one event.
        if self.zy_res is not None and self._complete_tail is None and self._task is None:
            self._complete_tail = self.store.peer.begin_settlement(api_key)

    def mark_forwarded(self):
        if self.zy_res is not None:
            self.zy_res.forwarded_to_upstream = True

    def observe_response(self, reply):
        headers = getattr(reply, "headers", None) or {}
        self.upstream.read_headers(headers)
        # HTTP 429 already refreshes below. A later in-band SSE 429 is a separate signal.
        if pool_version_advanced(self.store, headers) and reply.status_code != 429:
            self.store.refresh_after_429()
        self.observe_status(reply.status_code)

    def strip_upstream_meta(self, block):
        previous = self.upstream.pool_state_version
        public = self.upstream.strip_event(block)
        token = self.upstream.pool_state_version
        if token != previous and pool_version_advanced(self.store, {"X-AiStudio-Pool-State-Version": token}):
            self.store.refresh_after_429()
        return public

    def observe_status(self, status):
        if status != 200:
            self.saw_upstream_error = True
        if self.stream and status in (502, 504):
            self.stream_interrupted = True
        if status == 429 and not self._refreshed:
            self._refreshed = True
            self.store.refresh_after_429()

    def observe_reply(self, reply, spool):
        # Observe the complete JSON before the disconnect watcher can win the race.
        spool.seek(0)
        payload = spool.read()
        text, finish, usage = gw().cache_store.extract_reply(payload)
        failure = None
        if reply.status_code != 200 or gw().cache_store.extract_error(payload):
            failure = gw()._parse_upstream_error(payload, reply.status_code)
        else:
            self.pending_output_bytes = _observe_generation(payload, usage)
            if not self.pending_output_bytes:
                failure = 502, "empty_response", "Empty upstream response"
            else:
                self.meaningful_offset = _meaningful_byte_offset(payload)
        if failure:
            self.observe_status(failure[0])
        self.observe_payload(payload, usage)
        if not failure and text and (not self.zy_res or self.zy_res.save_payload):
            self.cache_reply = text, finish
        return failure

    def delivered(self):
        if self.pending_output_bytes:
            self.client_received_meaningful_output = True
            self.meaningful_output_bytes += self.pending_output_bytes
            self.pending_output_bytes = 0

    def observe_payload(self, block, usage):
        if usage:
            # Usage frames report cumulative counters, sometimes split over several frames.
            previous = self.usage or {}
            self.usage = {k: max(previous.get(k, 0), usage.get(k, 0))
                          for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
            self.usage["total_tokens"] = max(self.usage["total_tokens"],
                                              self.usage["prompt_tokens"] + self.usage["completion_tokens"])
        if self.zy_res and self.zy_res.save_payload and len(self.payload) < 262144:
            self.payload.extend(block[:262144 - len(self.payload)])

    def save_reply(self, api_key):
        if not self.cache_reply:
            return
        text, finish = self.cache_reply
        with gw().contextlib.suppress(Exception):
            gw().cache_store.save(
                api_key, gw()._cache_model_name(self.model), text, finish_reason=finish,
                usage=self.usage, request_hash=gw().cache_store.request_hash(self.body), is_stream=self.stream,
            )
            gw()._stats["cache_saved"] += 1

    async def settle_once(self, status=499, kind="", message="", *, cached=False):
        # Publish the task before the first await. Cancellation of the ASGI sender
        # must not cancel the peer RPC or let a second exit path release the lease.
        if self._task is None:
            if status == 499:
                kind = "client_closed_after_output" if self.client_received_meaningful_output else "client_closed"
                message = "Client disconnected"
            self._task = asyncio.create_task(self._finish(status, kind, message, cached))
            # Cancellation can precede the first step of _finish.
            self._task.add_done_callback(self._release)
        await await_settlement(self._task)

    def _release(self, task=None):
        res = self.zy_res
        if (task is not None and (task.cancelled() or task.exception() is not None)
                and res is not None and not (res.committed or res.released)):
            peer = self.store.peer
            intent = peer.settlement_intent(
                res, self.client_received_meaningful_output, self.saw_upstream_error, self._settled_tokens())
            peer.retain_unsettled(intent)
        if self._complete_tail is not None:
            self._complete_tail()
            self._complete_tail = None
        if self.op is not None:
            gw()._inflight_ops.pop(self.op, None)
            self.op = None

    def _record_log(self, **fields):
        res = self.zy_res
        # Replay either publishes the actual cost first or finds a linked row to repair.
        with self.store._lock:
            billed = res.ticket_cost if res.committed else 0
            log_id = self.store.record_log(**fields, ticket_cost=billed, billed_tickets=billed,
                                           upstream_total_tokens=self.upstream.tokens,
                                           upstream_retries=self.upstream.retries)
            if not (res.committed or res.released):
                self.store.peer.link_pending_log(res.lease_id, log_id)

    def _settled_tokens(self):
        usage = self.usage or {}
        total = int(usage.get("total_tokens") or 0)
        if self.client_received_meaningful_output and (not total or self.stream_interrupted):
            prompt = max(int(usage.get("prompt_tokens") or 0), (5 * self.zy_res.est_input_tokens + 3) // 4)
            completion = max(int(usage.get("completion_tokens") or 0), 1, (self.meaningful_output_bytes + 2) // 3)
            total = max(total, prompt + completion)
            self.usage = dict(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)
        return total

    async def _finish(self, status, kind, message, cached):
        zy_res = self.zy_res
        if zy_res is not None:
            await self.store.peer.finish_request(
                zy_res, commit=self.client_received_meaningful_output,
                record_error=self.saw_upstream_error, total_tokens=self._settled_tokens())
        self._release()
        if cached or not self.model:
            return
        elapsed = (gw().time.time() - self.t0) * 1000 if self.t0 else 0
        fields = {
            "key_id": self.kid, "key_name": self.kname, "model": self.model, "duration_ms": elapsed,
            "is_stream": self.stream, "usage": self.usage, "error_type": kind, "error_message": message,
        }
        if zy_res is not None:
            save = zy_res.save_payload
            try:
                await run_in_threadpool(
                    self._record_log, **fields, discord_id=zy_res.discord_id, protocol=self.protocol,
                    bucket_id=zy_res.bucket_id, status_code=status,
                    est_input_tokens=zy_res.est_input_tokens, save_payload=save,
                    request_payload=self.body[:131072].decode("utf-8", "ignore") if save else None,
                    response_payload=self.payload.decode("utf-8", "ignore")[:65536] if save else None,
                    client_ua=zy_res.client_ua, client_ip=zy_res.client_ip, ua_flagged=zy_res.ua_flagged,
                )
            except sqlite3.Error:
                # Logging must not turn a delivered, durably queued response into an ASGI error.
                logging.getLogger(__name__).warning("SQLite request log unavailable for %s", zy_res.lease_id)
        gw().log_store.record(**fields, status=status, is_cache=False)


def _response_cycle(send):
    """Find a Uvicorn cycle behind bound methods and ASGI middleware wrappers."""
    pending, seen = [send], set()
    while pending:
        obj = pending.pop()
        if obj is None or id(obj) in seen:
            continue
        seen.add(id(obj))
        if (isinstance(getattr(obj, "disconnected", None), bool)
                and isinstance(getattr(obj, "response_complete", None), bool)):
            return obj
        if callable(obj):
            pending.extend((getattr(obj, "__wrapped__", None), getattr(obj, "__self__", None)))
            for cell in getattr(obj, "__closure__", None) or ():
                try:
                    pending.append(cell.cell_contents)
                except ValueError:
                    pass  # Empty closure cell.


async def _send_until_disconnect(deliver, receive, send, reader=None):
    """Race ASGI delivery against disconnect, including a blocked response start."""
    cycle = _response_cycle(send)

    async def disconnected():
        while (await receive())["type"] != "http.disconnect":
            pass

    async def checked_send(message):
        if watcher.done() or (cycle is not None and cycle.disconnected):
            raise _Disconnected
        await send(message)
        # Uvicorn may return from drain without writing. A completed final write
        # also wakes receive() with http.disconnect, even on a healthy connection.
        final = message["type"] == "http.response.body" and not message.get("more_body", False)
        completed = cycle is not None and final and cycle.response_complete
        if not completed and ((cycle is not None and cycle.disconnected) or watcher.done()):
            raise _Disconnected

    watcher = asyncio.create_task(disconnected())
    sender = asyncio.create_task(deliver(checked_send))
    try:
        done, _ = await asyncio.wait((sender, watcher), return_when=asyncio.FIRST_COMPLETED)
        if sender in done:
            sender.result()
            return True
        watcher.result()
        return False
    except _Disconnected:
        return False
    finally:
        tasks = [watcher, sender]
        if reader is not None:
            tasks.append(reader)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class _DeliveredResponse(Response):
    """Observe downstream delivery separately from upstream generation."""

    def __init__(self, *, settlement, spool, failure, api_key, **kwargs):
        super().__init__(**kwargs)
        self.spool, self.settlement = spool, settlement
        self.failure, self.api_key = failure, api_key

    async def __call__(self, scope, receive, send):
        settlement = self.settlement

        async def deliver(send):
            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            self.spool.seek(0)
            sent = 0
            chunk = self.spool.read(65536)
            while following := self.spool.read(65536):
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
                sent += len(chunk)
                if sent >= settlement.meaningful_offset:
                    settlement.delivered()
                chunk = following
            settlement.begin_tail(self.api_key)
            await send({"type": "http.response.body", "body": chunk, "more_body": False})
            settlement.delivered()

        try:
            if await _send_until_disconnect(deliver, receive, send):
                await settlement.settle_once(*(self.failure or (self.status_code, "", "")))
                settlement.save_reply(self.api_key)
        finally:
            try:
                self.spool.close()
            finally:
                await settlement.settle_once()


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


class _QuotaStream(StreamingResponse):
    """Own the reservation even when sending response headers fails."""

    def __init__(self, content, *, settlement, api_key, task=None, **kwargs):
        super().__init__(content, **kwargs)
        self.settlement = settlement
        self.api_key = api_key
        self.task = task

    async def __call__(self, scope, receive, send):
        async def deliver(write):
            async def send_frame(message):
                if message["type"] == "http.response.body" and not message.get("more_body", False):
                    self.settlement.begin_tail(self.api_key)
                await write(message)
                if message.get("body"):
                    self.settlement.delivered()

            await self.stream_response(send_frame)

        try:
            if await _send_until_disconnect(deliver, receive, send, self.task):
                await self.settlement.settle_once(*self.settlement.stream_result)
                self.settlement.save_reply(self.api_key)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                await self.settlement.settle_once()


class _Events:
    def __init__(self, settlement):
        self.settlement = settlement
        self.first = asyncio.get_running_loop().create_future()
        self.queue = asyncio.Queue(maxsize=16)
        self.buffer = bytearray()
        self.http_status = None
        self._seen_block = False
        self._skip_lf = False

    async def put(self, block=None, error=None):
        # The queue may block or the consumer may never start. Observe first.
        frame = None
        if error:
            self.settlement.observe_status(error[0])
        if block is not None:
            if not self._seen_block:
                self._seen_block = True
                block = block.removeprefix(b"\xef\xbb\xbf")
            block = self.settlement.strip_upstream_meta(block)
            if not block:
                return
            frame = gw()._stream_outcome(block, strip_bom=False)
            frame["is_done"] = gw().cache_store.is_sse_done(block, strip_bom=False)
            frame["output_bytes"] = 0 if frame["is_done"] or frame["kind"] == "error" else _observe_generation(
                block, frame["usage"], sse=True, strip_bom=False)
            self.settlement.observe_payload(block, frame["usage"])
            if frame["kind"] == "error":
                self.settlement.observe_status(frame["status"])
            elif frame["output_bytes"]:
                frame.update(kind="ok", status=200, type="", msg="")
            else:
                frame["kind"] = "empty"
        if not self.first.done():
            # Report a partial first event's error in-band.
            self.first.set_result(None if error and self.buffer.strip() else error)
        await self.queue.put((block, error, frame))

    async def feed(self, chunk):
        if chunk:
            self.buffer.extend(chunk.removeprefix(b"\n") if self._skip_lf else chunk)
            self._skip_lf = False
        start = 0
        for match in re.finditer(rb"(?:\r\n|\n|\r){2}", self.buffer):
            if match[0] == b"\r\n":  # Backtracking can match one CRLF as two line endings.
                continue
            end = match.end()
            block = bytes(self.buffer[start:end])
            if end == len(self.buffer) and block.endswith(b"\r\n\r"):
                block += b"\n"
            await self.put(block)
            start = end
        if start == len(self.buffer) and self.buffer.endswith(b"\r"):
            self._skip_lf = True
        del self.buffer[:start]
        if len(self.buffer) > 8 * 1024 * 1024:
            raise ValueError("SSE frame exceeds limit")

    async def read(self, method, url, headers, body, unwrapper=None):
        try:
            if forwarding_blocked(self.settlement.store):
                return await self.put(error=_EGRESS_ERROR)
            self.settlement.mark_forwarded()
            headers = {**headers, "X-Zy-Include-Upstream-Meta": "1"}
            async with gw()._client.stream(method, url, headers=headers, content=body) as resp:
                self.settlement.observe_response(resp)
                if resp.status_code != 200:
                    # A slow error body must not turn known error headers into HTTP 200.
                    self.http_status = resp.status_code
                    try:
                        raw = self.settlement.strip_upstream_meta(await resp.aread())
                        _, _, usage = gw().cache_store.extract_reply(raw)
                        self.settlement.observe_payload(raw, usage)
                    except Exception:  # noqa: BLE001 - preserve the known HTTP error
                        raw = b""
                    await self.put(error=gw()._parse_upstream_error(raw, resp.status_code))
                    return
                async for chunk in resp.aiter_bytes():
                    await self.feed((unwrapper.feed(chunk) if unwrapper else chunk) or b"")
                if unwrapper:
                    await self.feed(unwrapper.finish() or b"")
            if self.buffer.strip():
                await self.put(error=(502, "api_error", "Truncated upstream SSE event"))
            else:
                await self.put()
        except Exception:  # noqa: BLE001 - always wake the SSE consumer
            await self.put(error=(502, "api_error", "Upstream stream interrupted"))


async def _sse_with_ping(
    method: str, url: str, headers: dict[str, str], body: bytes,
    api_key: str, model: str, kid="", kname="", t0=0.0, unwrapper=None,
    zy_res=None, protocol_name="openai", *, source=None, rt=None, delayed=False,
):
    standalone = source is None
    if standalone:
        source = _Events(_ProxySettlement(
            gw().zy_db.get_store(), zy_res, model, kid, kname, t0, body, protocol_name, True,
        ))
        rt = asyncio.create_task(source.read(method, url, headers, body, unwrapper))
    settlement = source.settlement
    stats = gw()._stream_outcome(b"")
    text = tempfile.SpooledTemporaryFile(max_size=65536, mode="w+", encoding="utf8")  # noqa: SIM115 - closed in finally
    save = zy_res is None or zy_res.save_payload
    pending_done = None
    try:
        if delayed and not source.buffer:
            yield b": ping\n\n"
        while True:
            try:
                block, error, frame = await asyncio.wait_for(source.queue.get(), gw().INTERVAL)
            except TimeoutError:
                if not source.buffer:
                    gw()._stats["ping_sent"] += 1
                    yield b": ping\n\n"
                continue
            if block is None:
                break
            if save and frame["text"] and text.tell() < 800000:
                text.write(frame["text"])
            if stats["kind"] != "error" and frame["kind"] != "empty":
                for key in ("kind", "status", "type", "msg"):
                    stats[key] = frame[key]
            stats["finish"] = frame.get("finish") or stats.get("finish")
            if frame["is_done"]:
                pending_done = block
            else:
                # Only the consumer sets this, never the read-ahead producer.
                settlement.pending_output_bytes = frame["output_bytes"]
                if frame.get("finish") or frame["kind"] == "error":
                    settlement.begin_tail(api_key)
                yield block
        outcome = stats
        text.seek(0)
        outcome["text"] = text.read(200000)
        if error or outcome["kind"] == "empty":
            code, kind, msg = error or (
                502, "empty_response" if pending_done else "api_error", outcome["msg"]
            )
            settlement.observe_status(code)
            outcome.update(kind="error", status=code, type=kind, msg=msg)
            frame = gw().json.dumps({"error": {"message": msg, "type": kind, "code": code}}, ensure_ascii=False)
            settlement.begin_tail(api_key)
            yield b"data: " + frame.encode() + b"\n\n"
        if pending_done or outcome["kind"] != "ok":
            settlement.pending_output_bytes = 0
            settlement.begin_tail(api_key)
            yield pending_done or b"data: [DONE]\n\n"
        # Under ASGI the final empty body can still fail after iterator exhaustion.
        settlement.stream_result = outcome["status"], outcome["type"], outcome["msg"]
        if outcome["kind"] == "ok" and outcome["text"] and save:
            settlement.cache_reply = outcome["text"], outcome["finish"]
        if standalone:
            await settlement.settle_once(*settlement.stream_result)
            settlement.save_reply(api_key)
    finally:
        try:
            rt.cancel()
            text.close()
        finally:
            if settlement.stream_result is None:
                await settlement.settle_once()
