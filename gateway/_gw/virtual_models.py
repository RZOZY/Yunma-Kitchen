from __future__ import annotations

from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response

from .facade import gw

# Keep postponed annotations resolvable by typing.get_type_hints.
zy_db = gw().zy_db

__all__ = (
    "_has_output",
    '_cache_replay_response', '_cache_base_model', '_cache_model_name', '_cache_miss_error',
    '_serve_cached_model', 'list_models', '_serve_quota_query_model', '_save_from_response',
)


def _cache_replay_response(model: str, item: dict[str, Any]) -> JSONResponse:
    payload = {
        "id": "chatcmpl-cache",
        "object": "chat.completion",
        "created": int(gw().time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": item.get("text") or ""},
                "finish_reason": item.get("finish_reason") or "stop",
            }
        ],
        "usage": item.get("usage") or {},
    }
    return gw().JSONResponse(
        content=payload,
        headers={
            "X-Gateway-Cache": "replay",
            "X-Gateway-Cache-Key": item.get("key_id") or "",
        },
    )


def _cache_base_model(model: str) -> str | None:
    """若 model 是缓存回放变体，返回去掉后缀的真实模型名；否则 None。"""
    if not model:
        return None
    low = model.lower()
    for suf in gw().CACHE_SUFFIXES:
        if low.endswith(suf.lower()):
            base = model[: len(model) - len(suf)].strip()
            return base or None
    return None


def _cache_model_name(model: str) -> str:
    """缓存统一按基础模型归槽：流式扛截断- / 抗截断- 前缀都剥掉，避免槽碎片化。"""
    name = model or ""
    changed = True
    while changed:
        changed = False
        for prefix in (gw().SEGMENTED_PREFIX, "抗截断-"):
            if name.startswith(prefix):
                name = name[len(prefix):]
                changed = True
    return name


def _cache_miss_error(base_model: str, model: str) -> JSONResponse:
    msg = (
        f"该 key 下模型「{base_model}」还没有缓存内容。"
        f"请先正常调用一次 {base_model}（不带后缀），成功后再请求 {model}。"
    )
    return gw()._oa_error(404, msg, "invalid_request_error", {"X-Gateway-Cache": "miss"})


async def _serve_cached_model(
    api_key: str, base_model: str, requested_model: str, wants_stream: bool
) -> Response:
    """把缓存正文按 OpenAI 协议回给下游，支持流式与非流式。"""
    item = gw().cache_store.peek(api_key, gw()._cache_model_name(base_model))
    if not item:
        return gw()._cache_miss_error(base_model, requested_model)

    text = item.get("text") or ""
    finish = item.get("finish_reason") or "stop"
    usage = item.get("usage") or {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    gw()._stats["cache_replay"] += 1

    common_headers = {
        "X-Gateway-Cache": "replay",
        "X-Gateway-Cache-Key": item.get("key_id") or "",
        # header 只能是 latin-1，模型名含中文必须 URL 编码
        "X-Gateway-Cache-From": gw().quote(base_model, safe=""),
    }

    if not wants_stream:
        payload = {
            "id": "chatcmpl-cache",
            "object": "chat.completion",
            "created": int(gw().time.time()),
            "model": requested_model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": finish,
                }
            ],
            "usage": usage,
        }
        return gw().JSONResponse(content=payload, headers=common_headers)

    async def gen():
        first = {
            "id": "chatcmpl-cache",
            "object": "chat.completion.chunk",
            "created": int(gw().time.time()),
            "model": requested_model,
            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
        }
        yield ("data: " + gw().json.dumps(first, ensure_ascii=False) + "\n\n").encode("utf-8")
        last = {
            "id": "chatcmpl-cache",
            "object": "chat.completion.chunk",
            "created": int(gw().time.time()),
            "model": requested_model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
        }
        yield ("data: " + gw().json.dumps(last, ensure_ascii=False) + "\n\n").encode("utf-8")
        if usage:
            tail = {
                "id": "chatcmpl-cache",
                "object": "chat.completion.chunk",
                "created": int(gw().time.time()),
                "model": requested_model,
                "choices": [],
                "usage": usage,
            }
            yield ("data: " + gw().json.dumps(tail, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"

    return gw().StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={**common_headers, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def list_models(request: Request) -> Response:
    """透传上游模型列表，并追加每个模型的 <model>-缓存 回放变体。"""
    assert gw()._client is not None

    # 与 proxy 一致的 slug 校验（这个路由独立注册，不走 proxy）
    _host = gw()._host_of(request)
    _slug = gw()._slug_of(_host)
    if _slug and _slug != gw().ADMIN_SLUG:
        _allowed = gw()._allowed_slug()
        if _allowed and _slug != _allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
    _quick = gw()._quick_guard(_host, request.method, "v1/models", request)
    if _quick is not None:
        return _quick

    _key = gw()._api_key(request)
    _zkey, _ltok = await gw()._verify_any_key(_key)
    _zpolicy: dict[str, Any] | None = None
    if _zkey is not None:
        _ok_acc, _acc_code, _acc_type, _acc_msg, _zpolicy = gw().zy_db.get_store().check_non_gen_key_access(
            _zkey,
            client_ua=request.headers.get("user-agent", ""),
            client_ip=gw()._client_ip(request),
        )
        if not _ok_acc:
            return gw()._oa_error(_acc_code, _acc_msg, _acc_type)
        gw().zy_discord_auth.maybe_schedule_background_reverify(
            client=gw()._client,
            store=gw().zy_db.get_store(),
            discord_id=_zkey.get("discord_id"),
        )
    elif not _ltok:
        return gw()._oa_error(401, "无效或已禁用的 API 密钥", "authentication_error")

    url = gw()._target("v1/models", request)
    headers = gw()._upstream_headers(gw()._fwd_headers(request))
    if _ltok is not None or (_zkey is not None and _zkey.get("owner_type") == "manual"):
        headers["X-Egg-Is-Admin"] = "1"
    if _zkey is not None and _zkey.get("discord_id"):
        headers["X-Egg-Discord-Id"] = str(_zkey["discord_id"])
    try:
        resp = await gw()._client.request("GET", url, headers=headers)
    except Exception as exc:  # noqa: BLE001
        return gw().JSONResponse(
            {"error": {"message": f"gateway upstream error: {exc}"}}, status_code=502
        )

    if resp.status_code != 200:
        return gw().Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=gw()._back_headers(resp),
        )

    try:
        data = gw().json.loads(resp.content.decode("utf-8"))
    except Exception:
        return gw().Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=gw()._back_headers(resp),
        )

    items = data.get("data")
    if not isinstance(items, list):
        return gw().Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=gw()._back_headers(resp),
        )

    items = [
        {**item, "id": mid} for item in items
        if isinstance(item, dict) and (mid := str(item.get("id") or "").strip())
        and not gw().is_retired_ai_studio_model(mid)
    ]

    # 记录真实模型名（用于缓存列表展示）
    real_ids = [str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")]
    gw()._MODELS_CACHE["at"] = gw().time.time()
    gw()._MODELS_CACHE["ids"] = real_ids

    if _zkey is not None:
        # 1:1 GGGateway clean catalog: expose only clean base pg-* models (and allowed external upstreams),
        # stripping legacy -缓存 / 抗截断- / 流式扛截断- / 思考后缀 / 查询额度 clutter from /v1/models dropdowns.
        _THINKING_SUFFIXES = ("-minimal", "-low", "-medium", "-high", "-xhigh")
        _zbuckets = (_zpolicy or {}).get("buckets") or gw().zy_db.get_store().list_buckets()
        clean_items: list[dict[str, Any]] = []
        seen_clean: set[str] = set()
        for m in items:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "").strip()
            if (
                not mid
                or mid == "查询额度"
                or mid.startswith(("抗截断-", gw().SEGMENTED_PREFIX, "续写-", "anti-truncation-", "antitrunc-"))
                or mid.endswith((*gw().CACHE_SUFFIXES, *_THINKING_SUFFIXES))
            ):
                continue
            if (
                gw().zy_resolve_bucket(mid, _zbuckets) == "other"
                and str(m.get("owned_by") or "") in ("google", "google-aistudio-playground", "")
            ):
                continue
            if mid in seen_clean:
                continue
            seen_clean.add(mid)
            clean_items.append(m)
        items = clean_items
        if _zkey.get("owner_type") == "discord" and _zkey.get("discord_id") and gw().zy_db.get_store().is_lottery_mode_enabled():
            _lstate = gw().zy_db.get_store().get_portal_lottery_state(str(_zkey["discord_id"]))
            _ag = ((_lstate.get("my_status") or {}).get("active_grant") or {}).get("bucket_id")
            if _ag:
                items.sort(
                    key=lambda m: 0 if gw().zy_resolve_bucket(str(m.get("id") or ""), _zbuckets) == _ag else 1
                )
        data["data"] = items

    if _zpolicy is not None and _zpolicy.get("allowed_models"):
        _zbuckets = _zpolicy.get("buckets")
        items = [
            m
            for m in items
            if isinstance(m, dict)
            and gw().zy_is_model_allowed(str(m.get("id") or ""), _zpolicy["allowed_models"], _zbuckets)
        ]
        data["data"] = items

    extra = []
    if _zkey is None:
        existing = set(real_ids)
        for m in items:
            if not isinstance(m, dict):
                continue
            mid = m.get("id")
            if not mid or str(mid).endswith(gw().CACHE_SUFFIXES):
                continue
            if str(mid).startswith(("抗截断-", gw().SEGMENTED_PREFIX)):
                continue
            alias = f"{mid}-缓存"
            if alias in existing:
                continue
            existing.add(alias)
            extra.append(
                {
                    "id": alias,
                    "object": "model",
                    "created": m.get("created") or 0,
                    "owned_by": m.get("owned_by") or "gateway-cache",
                    "permission": [],
                    "root": mid,
                    "parent": mid,
                }
            )

        if "查询额度" not in existing:
            existing.add("查询额度")
            extra.append(
                {
                    "id": "查询额度",
                    "object": "model",
                    "created": 0,
                    "owned_by": "yunma-kitchen",
                    "permission": [],
                    "root": "查询额度",
                    "parent": None,
                }
            )

    data["data"] = items + extra
    body = gw().json.dumps(data, ensure_ascii=False).encode("utf-8")
    out_headers = gw()._back_headers(resp)
    out_headers.pop("content-length", None)
    out_headers["content-length"] = str(len(body))
    out_headers["X-Gateway-Cache-Models"] = str(len(extra))
    return gw().Response(content=body, status_code=200, headers=out_headers)


async def _serve_quota_query_model(
    api_key: str,
    tok: dict[str, Any] | None,
    stream: bool,
) -> Response:
    known = await gw()._fetch_known_models()
    summary = gw().quota_store.summary(api_key, known)
    kid = gw().quota_store.key_id(api_key)
    st = gw().log_store.stats(kid)
    name = (tok or {}).get("name") or gw().quota_store.key_preview(api_key)
    search_flag = "允许" if (tok or {}).get("allow_web_search", True) else "禁止"
    lines = [
        f"**密钥：{name}**",
        f"- 联网搜索权限：{search_flag}",
        f"- 默认每模型上限：{summary.get('default', 0)} 次",
        f"- 累计调用：{st.get('total', 0)} 次（成功 {st.get('ok', 0)} 次，总 Token {st.get('total_tokens', 0)}）",
        "",
        "| 模型 | 已用 | 上限 | 剩余 | 状态 |",
        "|---|---:|---:|---:|---|",
    ]
    for m in summary.get("models") or []:
        mname = str(m.get("model") or "")
        status = "可用" if (m.get("remaining") or 0) > 0 else "已耗尽"
        lines.append(f"| {mname} | {m.get('used', 0)} | {m.get('limit', 0)} | {m.get('remaining', 0)} | {status} |")
    if not (summary.get("models") or []):
        lines.append("| 暂无模型记录 | - | - | - | - |")
    text = "\n".join(lines)
    entry = {"text": text, "finish_reason": "stop", "usage": None}
    if not stream:
        return gw()._cache_replay_response("查询额度", entry)

    async def _gen():
        frame = {
            "id": "chatcmpl-quota",
            "object": "chat.completion.chunk",
            "created": int(gw().time.time()),
            "model": "查询额度",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
        }
        yield ("data: " + gw().json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        end_frame = {
            "id": "chatcmpl-quota",
            "object": "chat.completion.chunk",
            "created": int(gw().time.time()),
            "model": "查询额度",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield ("data: " + gw().json.dumps(end_frame, ensure_ascii=False) + "\n\n").encode("utf-8")
        yield b"data: [DONE]\n\n"

    return gw().StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Egg-Quota-Check": "1"},
    )


def _has_output(payload: bytes) -> bool:
    if not payload.strip() or gw().cache_store.extract_error(payload):
        return False
    if gw()._stream_outcome(payload)["kind"] == "ok":
        return True
    # Native Gemini responses carry candidates instead of OpenAI choices.
    for line in (payload.splitlines() if payload.lstrip().startswith(b"data:") else [payload]):
        try:
            obj = gw().json.loads(line.removeprefix(b"data:").strip())
            for candidate in obj.get("candidates", []):
                for part in candidate.get("content", {}).get("parts", []):
                    if part.get("text") or part.get("functionCall") or part.get("inlineData"):
                        return True
        except (ValueError, TypeError, AttributeError):
            continue
    return False


def _save_from_response(
    api_key: str, model: str, resp: httpx.Response, body: bytes, *,
    is_stream: bool, content: bytes | None = None,
    zy_res: zy_db.QuotaReservation | None = None,
) -> dict[str, int] | None:
    """成功打到上游时记一次用量并按隐私开关存缓存，返回规范化 usage（拿不到返回 None）。"""
    payload = resp.content if content is None else content
    if resp.status_code != 200 or not model or not gw()._has_output(payload):
        return None
    if zy_res is None:
        # 旧版 token_store 配额扣次（ZyStore 键在主流程 commit_quota_slot 扣次）
        gw().quota_store.consume(api_key, model)
    try:
        text, finish, usage = gw().cache_store.extract_reply(payload)
    except Exception:
        return None
    # 按 Key 隐私隔离：未开启 save_payload 的 ZyStore Key 绝不将用户对话内容落盘缓存
    allow_cache = True if zy_res is None else bool(zy_res.save_payload)
    if text and allow_cache:
        try:
            gw().cache_store.save(
                api_key,
                gw()._cache_model_name(model),
                text,
                finish_reason=finish,
                usage=usage,
                request_hash=gw().cache_store.request_hash(body),
                is_stream=is_stream,
            )
            gw()._stats["cache_saved"] += 1
        except Exception:
            pass
    return usage
