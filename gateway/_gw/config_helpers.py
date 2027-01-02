from __future__ import annotations

import asyncio
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from gateway.zy.buckets import DEFAULT_MODEL_BUCKETS

from .facade import gw

__all__ = (
    '_upstream_admin_token', '_upstream_headers', '_rewrite_thinking', '_ensure_stream_usage',
    '_normalize_domain_suffix', '_fwd_headers', '_back_headers', '_target', '_api_key',
    '_parse_gemini_route', '_verify_any_key', '_model_of', '_is_public', '_host_of', '_slug_of',
    '_allowed_slug', '_read_quick_url', '_quick_host', '_quick_guard', '_localize_error',
    '_parse_upstream_error', '_oa_error', '_slug_reject', '_error_fields', '_stream_outcome',
    '_opt_ts', '_fetch_known_models', '_known_models', '_load_token_index', '_token_index',
    '_token_display_index', '_all_token_names', '_ensure_admin_unlimited_quota',
    '_token_index_cached', '_dedup_models', '_strip_search_tools_from_body',
)


def _upstream_admin_token() -> str:
    return (
        gw().os.getenv("GATEWAY_UPSTREAM_ADMIN_PASSWORD")
        or gw().os.getenv("AISTUDIO_WEB_PASSWORD")
        or gw().UPSTREAM_ADMIN_PASSWORD
        or ""
    ).strip()


def _upstream_headers(headers: dict[str, str], *, method="GET", target_path="/v1/models",
                      discord_id="", is_admin=False) -> dict[str, str]:
    import hashlib
    import hmac

    out = {k: v for k, v in headers.items() if not k.lower().startswith(("x-egg-", "x-relay-"))}
    # Even unsigned requests must never look like direct password authentication.
    out["X-Relay-Source"] = "sumo-gateway"
    secret = gw().os.getenv("EGG_INTERNAL_RELAY_SECRET", "").strip() or _upstream_admin_token()
    if secret:
        ts, bit = str(int(gw().time.time())), str(int(bool(is_admin)))
        payload = f"{ts}\n{bit}\n{discord_id}\n{method.upper()}\n{target_path}"
        out["X-Egg-Discord-Id"] = discord_id
        out["X-Egg-Is-Admin"] = bit
        out["X-Egg-Relay-Ts"] = ts
        out["X-Egg-Relay-Sig"] = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if gw().UPSTREAM_API_KEY:
        for k in list(out.keys()):
            if k.lower() in ("authorization", "x-api-key", "x-goog-api-key"):
                out.pop(k, None)
        out["Authorization"] = f"Bearer {gw().UPSTREAM_API_KEY}"
    return out


def _rewrite_thinking(body: bytes) -> bytes:
    """按 GATEWAY_FORCE_THINKING 改写请求体里的 reasoning_effort。

    上游 aistudio-api 的「思考强度」只是默认值，客户端一旦自己传了
    reasoning_effort 就会覆盖它。要让上游配置真正生效，必须在这里动手。
    """
    if not gw().FORCE_THINKING:
        return body
    try:
        obj = gw().json.loads(body)
    except Exception:
        return body
    if not isinstance(obj, dict):
        return body

    keys = ("reasoning_effort", "reasoningEffort", "reasoning")
    changed = False
    for k in keys:
        if k not in obj:
            continue
        if gw().FORCE_THINKING == "off":
            obj.pop(k, None)
        else:
            obj[k] = gw().FORCE_THINKING
        changed = True

    if not changed:
        return body
    try:
        return gw().json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except Exception:
        return body


def _ensure_stream_usage(body: bytes) -> bytes:
    """流式请求补上 stream_options.include_usage=true。

    OpenAI 协议下流式响应只有显式要求才回 usage，而客户端（酒馆）基本不传，
    于是网关卡在「拿不到 token 数」这一步。用户显式写 include_usage=false
    时尊重原意，不覆盖。
    """
    try:
        obj = gw().json.loads(body)
    except Exception:
        return body
    if not isinstance(obj, dict):
        return body
    opts = obj.get("stream_options")
    if isinstance(opts, dict) and opts.get("include_usage") is False:
        return body
    merged = dict(opts) if isinstance(opts, dict) else {}
    merged["include_usage"] = True
    obj["stream_options"] = merged
    try:
        return gw().json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except Exception:
        return body


def _normalize_domain_suffix(raw: str) -> str:
    val = (raw or "").strip().lower()
    if not val:
        return ".example.com"
    return val if val.startswith(".") else "." + val


def _fwd_headers(request: Request) -> dict[str, str]:
    return {
        k: v for k, v in request.headers.items()
        if k.lower() not in gw()._HOP
        and k.lower() not in ("cookie", "x-csrf-token")
        and not k.lower().startswith(("x-egg-", "x-relay-"))
    }


def _back_headers(resp: httpx.Response) -> dict[str, str]:
    return {k: v for k, v in resp.headers.items() if k.lower() not in gw()._HOP}


def _target(path: str, request: Request) -> str:
    url = f"{gw().UPSTREAM}/{path}"
    if request.url.query:
        pairs = [
            (k, v)
            for k, v in gw().parse_qsl(request.url.query, keep_blank_values=True)
            if k.lower() != "key"
        ]
        if pairs:
            url += "?" + gw().urlencode(pairs)
    return url


def _api_key(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    for hdr in ("x-api-key", "x-goog-api-key"):
        val = (request.headers.get(hdr) or "").strip()
        if val:
            return val
    qkey = (request.query_params.get("key") or "").strip()
    if qkey:
        return qkey
    return ""


def _parse_gemini_route(normalized: str) -> tuple[bool, bool, str]:
    """Return (is_gemini_gen, is_gemini_stream, model_name) for /v1beta/models/{m}:*."""
    m = gw()._GEMINI_GEN_RE.match(normalized)
    if not m:
        return False, False, ""
    match = gw().re.fullmatch(r"models/([^/:]+)", m.group(1))
    model_name = match.group(1).strip() if match else ""
    action = m.group(2).lower()
    return True, action == "streamgeneratecontent", model_name


async def _verify_any_key(api_key: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Preserve the return shape while accepting Discord-bound keys only."""
    if not api_key:
        return None, None
    store = gw().zy_db.get_store()
    zkey = store.get_key_by_value(api_key)
    if zkey is not None:
        return zkey, None
    if store.peer.enabled and api_key.startswith("sk-"):
        await store.peer.pull(quick=True)
        return store.get_key_by_value(api_key), None
    return None, None


def _model_of(body: bytes) -> str:
    if not body:
        return ""
    try:
        obj = gw().json.loads(body)
        if isinstance(obj, dict):
            return str(obj.get("model") or "").strip()
    except Exception:
        pass
    return ""


def _is_public(request: Request) -> bool:
    """经过 Cloudflare 的请求一定带 CF-Connecting-IP / CF-Ray。"""
    h = request.headers
    return bool(h.get("cf-connecting-ip") or h.get("cf-ray"))


def _host_of(request: Request) -> str:
    raw = (request.headers.get("host") or "").strip()
    if not raw:
        return ""
    try:
        parsed = gw().urlsplit(f"//{raw}")
        if parsed.hostname:
            return parsed.hostname.lower()
    except Exception:
        pass
    return raw.split(":")[0].strip().lower()


def _slug_of(host: str) -> str:
    """从 <slug>.example.com 里取出 slug；不是本域名返回空串。"""
    if host.endswith(gw().DOMAIN_SUFFIX):
        return host[: -len(gw().DOMAIN_SUFFIX)]
    return ""


def _allowed_slug() -> str:
    """读取当天放行的 slug；文件不存在或为空表示不限制。"""
    try:
        return gw().SLUG_FILE.read_text(encoding="utf-8").strip().lower()
    except Exception:
        return ""


def _read_quick_url() -> str:
    """读取当前临时隧道地址；不是 https://*.trycloudflare.com 一律当没有。"""
    try:
        raw = gw().QUICK_URL_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""
    url = raw.rstrip("/")
    if not url.startswith("https://"):
        return ""
    if not gw()._QUICK_URL_RE.fullmatch(url):
        return ""
    return url


def _quick_host() -> str:
    """当前临时隧道的 hostname（小写）；文件里没有有效地址时返回空串。"""
    url = gw()._read_quick_url()
    return url[len("https://"):].lower() if url else ""


def _quick_guard(
    host: str, method: str, normalized: str, request: Request | None = None
) -> JSONResponse | None:
    """临时域名隔离：只认当前那一个，默认只放行 /v1/*。

    旧的 quick tunnel 地址在换新后立即 404，避免朋友继续用废链接，
    也避免有人拿它访问管理后台路径（除非已通过私密入口完成登录或开启 GATEWAY_QUICK_ALLOW_ADMIN=1）。
    """
    if not host.endswith(".trycloudflare.com"):
        return None
    current = gw()._quick_host()
    if current and host != current:
        return gw()._slug_reject("该临时地址已失效，请向管理员获取最新地址。")
    if gw().QUICK_ALLOW_ADMIN or (request is not None and gw()._admin_cookie_ok(request)):
        return None
    if normalized.startswith("portal-"):
        return None
    _pub_allowed = (
        normalized in ("", "portal", "my", "v1/my-quota", "__zy/admin/accounts/sync-by-token")
        or normalized.startswith(("v1/", "v1beta/", "auth/discord/", "api/portal/"))
        or normalized in ("v1", "v1beta")
    )
    if method != "OPTIONS" and not _pub_allowed:
        return gw()._slug_reject("该地址只提供公益门户与 API 服务。")
    return None


def _localize_error(raw: bytes, status: int) -> bytes | None:
    """把上游英文错误转成中文，同时把 type/code 对齐 aistudio-api。"""
    try:
        obj = gw().json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    err = obj.get("error")
    if not isinstance(err, dict):
        return None

    raw_msg = str(err.get("message") or "")
    if "（原始信息：" in raw_msg or any("\u4e00" <= ch <= "\u9fff" for ch in raw_msg):
        # 已中文化过：原样保留，避免二次翻译把真实原因抹成通用文案
        err["message"] = raw_msg
    else:
        low = raw_msg.lower()
        cn = None
        for kw, text in gw()._CN_ERROR_HINTS:
            if kw in low:
                cn = text
                break
        if cn is None:
            cn = "上游返回错误，请稍后重试" if status >= 500 else "请求失败"
        tail = f"（原始信息：{raw_msg[:220]}）" if raw_msg else ""
        err["message"] = f"{cn}{tail}"

    existing = str(err.get("type") or "").strip()
    if status == 429:
        err["type"] = "rate_limit_error"
    elif status == 401:
        err["type"] = "authentication_error"
    elif status == 403:
        err["type"] = "permission_error"
    elif existing:
        # 429/401/403 之外：上游自己给了有效 type 就保留，别硬改成 api_error
        err["type"] = existing
    elif status >= 500:
        err["type"] = "api_error"
    else:
        err["type"] = "invalid_request_error"
    err["code"] = status

    return gw().json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _parse_upstream_error(raw: bytes, fallback_status: int) -> tuple[int, str, str]:
    """把上游错误体对齐成 (code, type, message)。

    真实 HTTP 状态码优先（503/429/400/500 原样还原），其次才用错误体里的 code；
    都没有才退到 502。消息优先用 _localize_error 的中文化结果。
    """
    parsed = gw().cache_store.extract_error(raw)
    if fallback_status >= 400:
        code = fallback_status
    elif parsed:
        code = parsed[0]
    else:
        code = 502

    err_type = parsed[1] if parsed else "upstream_error"
    message = parsed[2] if parsed else ""

    localized = gw()._localize_error(raw, code)
    if localized:
        try:
            obj = gw().json.loads(localized.decode("utf-8"))
            err = obj.get("error") if isinstance(obj, dict) else None
            if isinstance(err, dict):
                message = str(err.get("message") or message)
                err_type = str(err.get("type") or err_type)
        except Exception:
            pass

    if not message:
        message = raw.decode("utf-8", "ignore").strip()[:220] or f"上游返回 HTTP {code}"
    return code, err_type, message


def _oa_error(
    status: int,
    message: str,
    err_type: str = "invalid_request_error",
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    """与 aistudio-api 的 OpenAI 兼容错误格式完全一致。

    aistudio-api 的格式：{"error": {"message": ..., "type": ..., "code": <HTTP 状态码数字>}}
    其中 type 取值：authentication_error / permission_error / rate_limit_error /
                   invalid_request_error / api_error
    """
    return gw().JSONResponse(
        content={"error": {"message": message, "type": err_type, "code": status}},
        status_code=status,
        headers=dict(extra_headers or {}),
    )


def _slug_reject(message: str) -> JSONResponse:
    return gw()._oa_error(404, message, "invalid_request_error")


def _error_fields(status: int, body: bytes) -> tuple[str, str]:
    """从上游响应体里取 (error_type, error_message)，日志与前端共用一套口径。"""
    if status < 400:
        return "", ""
    _, err_type, message = gw()._parse_upstream_error(body, status)
    return err_type, message[:300]


def _stream_outcome(raw: bytes, *, strip_bom: bool = True) -> dict[str, Any]:
    """流结束后的统一判定：内嵌 error / 空流 / 正常，顺带解析正文与 usage。

    「纯工具调用」正文本来就是空的，用 has_tool_calls 区分，避免误判为空流。
    """
    try:
        text, finish, usage = gw().cache_store.extract_reply(raw, strip_bom=strip_bom)
        error = gw().cache_store.extract_error(raw, strip_bom=strip_bom)
        tools = gw().cache_store.has_tool_calls(raw, strip_bom=strip_bom)
    except Exception:
        text, finish, usage, error, tools = "", None, None, None, False

    if error:
        code, err_type, message = error
        return {
            "kind": "error", "status": code, "type": err_type, "msg": message,
            "text": text, "finish": finish, "usage": usage,
        }
    if not text and not tools:
        return {
            "kind": "empty", "status": 502, "type": "empty_response",
            "msg": "上游返回了空回复（0 输出且无正文），请重试",
            "text": text, "finish": finish, "usage": usage,
        }
    return {
        "kind": "ok", "status": 200, "type": "", "msg": "",
        "text": text, "finish": finish, "usage": usage,
    }


def _opt_ts(raw: str | None) -> float | None:
    """周期参数（Unix 秒）：空值/非法值一律当「未传」，由 log_store 退化为不限。"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


_BUILTIN_IDS = tuple(bucket["id"] for bucket in DEFAULT_MODEL_BUCKETS)
_CATALOG_TTL = 60.0
_CATALOG_RETRY = 5.0


def _fallback_catalog(beta: bool):
    if beta:
        return [{"name": "models/" + mid, "displayName": mid,
                 "supportedGenerationMethods": ["generateContent", "streamGenerateContent", "countTokens"]}
                for mid in _BUILTIN_IDS]
    return [{"id": mid, "object": "model", "owned_by": "google-aistudio-playground"} for mid in _BUILTIN_IDS]


async def _refresh_catalog(cache, client, path, beta):
    # Never seed a shared snapshot with the caller's credentials, query or policy.
    ttl = _CATALOG_RETRY
    try:
        url = f"{gw().UPSTREAM}/{path}"
        headers = gw()._upstream_headers({}, target_path=httpx.URL(url).path)
        async with asyncio.timeout(8):
            reply = await client.request("GET", url, headers=headers)
        if reply.status_code != 200:
            return
        items = reply.json().get("models" if beta else "data")
        field = "name" if beta else "id"
        if not isinstance(items, list):
            return
        catalog = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get(field), str):
                continue
            mid = item[field].strip().removeprefix("models/")
            if mid and not gw().is_retired_ai_studio_model(mid):
                catalog.append({**item, field: "models/" + mid if beta else mid})
        if catalog:
            cache[path] = catalog
            if not beta:
                cache["ids"] = [item["id"] for item in catalog]
            ttl = _CATALOG_TTL
    except (httpx.HTTPError, OSError, ValueError, AttributeError, RuntimeError):
        pass  # Keep the last good snapshot and retry after a short backoff.
    finally:
        cache[path + ":refresh"] = gw().time.monotonic() + ttl


def model_snapshot(beta=False):
    path = "v1beta/models" if beta else "v1/models"
    cache, client = gw()._MODELS_CACHE, gw()._client
    tasks = gw()._MODEL_REFRESH_TASKS
    if (client is not None and not gw()._shutting_down and path not in tasks
            and gw().time.monotonic() >= cache.get(path + ":refresh", 0)):
        tasks[path] = asyncio.create_task(
            _refresh_catalog(cache, client, path, beta), name="refresh-" + path,
        )
        tasks[path].add_done_callback(lambda _: tasks.pop(path, None))
    return cache.get(path) or _fallback_catalog(beta)


async def _fetch_known_models() -> list[str]:
    model_snapshot()
    return _known_models()


def _known_models() -> list[str]:
    return gw()._dedup_models(gw()._MODELS_CACHE.get("ids") or _BUILTIN_IDS)


def _load_token_index() -> tuple[dict[str, dict[str, str]], bool]:
    """优先读原生 token_store；若指定了 GATEWAY_NEWAPI_DB（测试/迁移）则兼容读取。"""
    db = (gw().os.getenv("GATEWAY_NEWAPI_DB") or "").strip()
    if db and gw().Path(db).is_file():
        out: dict[str, dict[str, str]] = {}
        try:
            import sqlite3

            with gw().contextlib.closing(sqlite3.connect(db, timeout=5.0)) as c:
                try:
                    rows = c.execute(
                        "select name, key from tokens where deleted_at is null"
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = c.execute("select name, key from tokens").fetchall()
            for name, key in rows:
                if not key:
                    continue
                full = "sk-" + str(key)
                kid = gw().hashlib.sha256(full.encode("utf-8")).hexdigest()[:16]
                out[kid] = {"name": str(name or ""), "key": full}
            return out, True
        except Exception:
            pass
    return gw().token_store.index_active(), True


def _token_index() -> dict[str, dict[str, str]]:
    """建立活跃 key_id -> {name, key} 映射。"""
    out, _ = gw()._load_token_index()
    return out


def _token_display_index() -> dict[str, dict[str, Any]]:
    """tokens 全量的 key_id -> {name, deleted}，用于缓存与日志展示。"""
    db = (gw().os.getenv("GATEWAY_NEWAPI_DB") or "").strip()
    if db and gw().Path(db).is_file():
        out: dict[str, dict[str, Any]] = {}
        try:
            import sqlite3

            with gw().contextlib.closing(sqlite3.connect(db, timeout=5.0)) as c:
                rows = c.execute("select name, key, deleted_at from tokens").fetchall()
            for name, key, deleted_at in rows:
                if not key:
                    continue
                kid = gw().hashlib.sha256(("sk-" + str(key)).encode("utf-8")).hexdigest()[:16]
                out[kid] = {"name": str(name or "").strip(), "deleted": bool(deleted_at)}
            return out
        except Exception:
            pass
    return gw().token_store.display_index()


def _all_token_names() -> dict[str, str]:
    """tokens 表全量（含已软删除）的 key_id -> name，仅用于日志显示真实名字。"""
    return {
        kid: str(info["name"])
        for kid, info in gw()._token_display_index().items()
        if info.get("name")
    }


def _ensure_admin_unlimited_quota(db_path: str | None = None) -> int:
    """确保 New API 数据库中管理员账号（role >= 10）永不因钱包额度归零而受阻。"""
    try:
        import sqlite3

        db = db_path or gw().os.getenv("GATEWAY_NEWAPI_DB") or "./new-api/one-api.db"
        if not gw().Path(db).is_file():
            return 0
        c = sqlite3.connect(db, timeout=5.0)
        try:
            cur = c.execute(
                "UPDATE users SET quota = ? WHERE role >= 10 AND (quota IS NULL OR quota < ?)",
                (gw()._ADMIN_QUOTA_TARGET, gw()._ADMIN_QUOTA_FLOOR),
            )
            changed = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            if changed:
                c.commit()
            return changed
        finally:
            c.close()
    except Exception:
        return 0


def _token_index_cached() -> dict[str, dict[str, str]]:
    now = gw().time.time()
    if now - float(gw()._TOKEN_IDX_CACHE["at"]) > 60:
        gw()._ensure_admin_unlimited_quota()
        gw()._TOKEN_IDX_CACHE["data"] = gw()._token_index()
        gw()._TOKEN_IDX_CACHE["at"] = now
    return gw()._TOKEN_IDX_CACHE["data"]


def _dedup_models(known: list[str]) -> list[str]:
    """把 流式扛截断- / 抗截断- 折叠成基础模型名，去重后按名称排序。"""
    out: list[str] = []
    for m in known:
        base = gw().cache_store._base_model(m)
        if base and base not in out:
            out.append(base)
    return sorted(out)


def _strip_search_tools_from_body(body: bytes) -> bytes:
    if not body:
        return body
    try:
        obj = gw().json.loads(body)
        if not isinstance(obj, dict):
            return body
        changed = "web_search_options" in obj
        obj.pop("web_search_options", None)
        tools = obj.get("tools")
        if isinstance(tools, list):
            kept = []
            for t in tools:
                if not isinstance(t, dict):
                    kept.append(t)
                    continue
                t_type = str(t.get("type") or "").strip().lower()
                if t_type in gw()._SEARCH_TOOL_TYPES:
                    changed = True
                    continue
                cleaned = {k: v for k, v in t.items() if k not in gw()._SEARCH_NATIVE_KEYS}
                if len(cleaned) != len(t):
                    changed = True
                if not cleaned:
                    continue
                kept.append(cleaned)
            if kept:
                obj["tools"] = kept
            else:
                obj.pop("tools", None)
        if not changed:
            return body
        return gw().json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except Exception:
        return body
