from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from .config_helpers import model_snapshot
from .facade import gw

__all__ = (
    '_cache_replay_response', '_cache_base_model', '_cache_model_name', '_cache_miss_error',
    '_serve_cached_model', 'list_models', '_serve_quota_query_model',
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
    """返回旗舰模型与可访问的独立上游模型。"""
    if gw()._shutting_down:
        return gw()._drain_response()
    path = request.url.path.strip("/")
    beta = path == "v1beta/models"

    # 与 proxy 一致的 slug 校验（这个路由独立注册，不走 proxy）
    _host = gw()._host_of(request)
    _slug = gw()._slug_of(_host)
    if _slug and _slug != gw().ADMIN_SLUG:
        _allowed = gw()._allowed_slug()
        if _allowed and _slug != _allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
    _quick = gw()._quick_guard(_host, request.method, path, request)
    if _quick is not None:
        return _quick

    store = gw().zy_db.get_store()
    api_key = gw()._api_key(request)
    key, _ = await gw()._verify_any_key(api_key)
    if key is None:
        reason, message = store.invalid_key_error(api_key)
        return gw()._oa_error(401, message, reason)
    ok, code, kind, message, policy = store.check_non_gen_key_access(
        key, client_ua=request.headers.get("user-agent", ""), client_ip=gw()._client_ip(request),
    )
    if not ok:
        return gw()._oa_error(code, message, kind)
    gw().zy_discord_auth.maybe_schedule_background_reverify(
        client=gw()._client, store=store, discord_id=key.get("discord_id"),
    )

    # The access check already read today's grants and enabled buckets from SQLite.
    buckets = policy.get("buckets")
    if buckets is None:
        buckets = store.list_buckets()
    won = {bid for bid, limit in policy.get("bucket_limits", {}).items() if limit > 0}
    priority, others, seen = [], [], set()
    suffixes = (*gw().CACHE_SUFFIXES, "-minimal", "-low", "-medium", "-high", "-xhigh")
    for item in model_snapshot(beta):
        mid = item["name"].removeprefix("models/") if beta else item["id"]
        if (mid in seen or mid == "查询额度" or mid.endswith(suffixes)
                or mid.startswith(("抗截断-", gw().SEGMENTED_PREFIX, "续写-", "anti-truncation-", "antitrunc-"))):
            continue
        bucket = gw().zy_resolve_bucket(mid, buckets)
        if bucket == "other" and (gw().is_google_family_model(mid)
                                  or item.get("owned_by", "") in ("google", "google-aistudio-playground", "")):
            continue
        if not gw().zy_is_model_allowed(mid, policy.get("allowed_models"), buckets):
            continue
        seen.add(mid)
        (priority if bucket in won else others).append(item)

    items = priority + others
    return JSONResponse(
        {"models": items} if beta else {"object": "list", "data": items},
        headers={"Cache-Control": "private, no-store", "X-Gateway-Cache-Models": "0"},
    )


async def _serve_quota_query_model(
    api_key: str,
    tok: dict[str, Any] | None,
    stream: bool,
) -> Response:
    snapshot = gw().zy_db.get_store().get_quota_snapshot_for_key(tok)
    summary = {"models": [dict(b, model=b["id"]) for b in snapshot["buckets"]]}
    kid = gw().quota_store.key_id(api_key)
    st = gw().log_store.stats(kid)
    name = (tok or {}).get("name") or gw().quota_store.key_preview(api_key)
    search_flag = "允许" if (tok or {}).get("allow_web_search", True) else "禁止"
    lines = [
        f"**密钥：{name}**",
        f"- 联网搜索权限：{search_flag}",
        f"- 今日剩余额度：{snapshot['daily_total_remaining']}（-1 表示不限）",
        f"- 累计调用：{st.get('total', 0)} 次（成功 {st.get('ok', 0)} 次，总 Token {st.get('total_tokens', 0)}）",
        "",
        "| 模型 | 已用 | 上限 | 剩余 | 状态 |",
        "|---|---:|---:|---:|---|",
    ]
    for m in summary.get("models") or []:
        mname = str(m.get("model") or "")
        status = "可用" if m.get("remaining") else "已耗尽"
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
