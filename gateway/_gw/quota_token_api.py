from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response
from starlette.requests import ClientDisconnect

from .facade import gw

__all__ = (
    'quota_model_defaults_get', 'quota_model_defaults_set', 'quota_keys', 'quota_get',
    'quota_set_default', 'quota_set_model', 'quota_reset',
    'cache_list', 'cache_one', 'cache_arm', 'cache_disarm', 'cache_clear',
    'api_token_list', 'api_token_create', 'api_token_toggle', 'api_token_toggle_search',
    'api_token_delete', 'my_quota_api',
)


async def quota_model_defaults_get(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    cfg = gw().quota_store.get_model_defaults()
    rows = []
    for m in await gw()._fetch_known_models():
        custom = cfg["model_defaults"].get(m)
        rows.append(
            {
                "model": m,
                "custom": custom,
                "effective": (custom if custom is not None else cfg["fallback_default"]),
            }
        )
    return gw().JSONResponse(
        {
            "success": True,
            "rows": rows,
            "fallback_default": cfg["fallback_default"],
        }
    )


async def quota_model_defaults_set(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except ClientDisconnect:
        raise
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)

    # 设置兜底默认值
    if "fallback_default" in body:
        try:
            n = int(body["fallback_default"])
        except Exception:
            return gw().JSONResponse({"success": False, "message": "必须是整数"}, status_code=400)
        gw().quota_store.set_fallback_default(n)

    model = str(body.get("model") or "").strip()
    if model:
        raw = body.get("n", None)
        if raw is None or str(raw).strip() == "":
            gw().quota_store.set_model_default(model, None)
        else:
            try:
                n = int(raw)
            except Exception:
                return gw().JSONResponse({"success": False, "message": "必须是整数"}, status_code=400)
            gw().quota_store.set_model_default(model, n)

    cfg = gw().quota_store.get_model_defaults()
    rows = []
    for m in await gw()._fetch_known_models():
        custom = cfg["model_defaults"].get(m)
        rows.append(
            {
                "model": m,
                "custom": custom,
                "effective": (custom if custom is not None else cfg["fallback_default"]),
            }
        )
    return gw().JSONResponse(
        {"success": True, "rows": rows, "fallback_default": cfg["fallback_default"]}
    )


async def quota_keys(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    keys = gw().quota_store.list_all_keys()
    idx, db_ok = gw()._load_token_index()
    if db_ok:
        keys = [k for k in keys if k["key_id"] in idx]
    for k in keys:
        info = idx.get(k["key_id"]) or {}
        k["name"] = info.get("name") or ""
        k["key"] = info.get("key") or ""
    # 把 New API 里有、但还没被调用过的密钥也补进来，方便提前设配额
    seen = {k["key_id"] for k in keys}
    for kid, info in idx.items():
        if kid in seen:
            continue
        keys.append(
            {
                "key_id": kid,
                "name": info.get("name") or "",
                "key": info.get("key") or "",
                "preview": gw().quota_store.key_preview(info.get("key") or ""),
                "default": gw().quota_store.default_quota(),
                "custom_models": 0,
                "total_used": 0,
                "updated_at": 0,
            }
        )
    return gw().JSONResponse({"success": True, "keys": keys})


async def quota_get(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    key = (request.query_params.get("key") or "").strip()
    if not key:
        return gw().JSONResponse({"success": False, "message": "缺少 key"}, status_code=400)
    known = await gw()._fetch_known_models()
    data = gw().quota_store.summary(key, known)
    return gw().JSONResponse({"success": True, **data})


async def quota_set_default(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except ClientDisconnect:
        raise
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)
    key = str(body.get("key") or "").strip()
    if not key:
        return gw().JSONResponse({"success": False, "message": "缺少 key"}, status_code=400)
    try:
        n = int(body.get("n"))
    except Exception:
        return gw().JSONResponse({"success": False, "message": "次数必须是整数"}, status_code=400)
    gw().quota_store.set_default(key, n)
    known = gw()._known_models()
    return gw().JSONResponse({"success": True, **gw().quota_store.summary(key, known)})


async def quota_set_model(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except ClientDisconnect:
        raise
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)
    key = str(body.get("key") or "").strip()
    model = str(body.get("model") or "").strip()
    if not key or not model:
        return gw().JSONResponse({"success": False, "message": "缺少 key 或 model"}, status_code=400)

    known = gw()._known_models()
    # n 为空 / null 表示「取消该模型的个性化，回落到默认」
    raw = body.get("n", None)
    if raw is None or str(raw).strip() == "":
        gw().quota_store.remove_model(key, model)
    else:
        try:
            n = int(raw)
        except Exception:
            return gw().JSONResponse({"success": False, "message": "次数必须是整数"}, status_code=400)
        gw().quota_store.set_model(key, model, n)
    return gw().JSONResponse({"success": True, **gw().quota_store.summary(key, known)})


async def quota_reset(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except ClientDisconnect:
        raise
    except Exception:
        body = {}
    key = str(body.get("key") or "").strip()
    if not key:
        return gw().JSONResponse({"success": False, "message": "缺少 key"}, status_code=400)
    model = body.get("model")
    gw().quota_store.reset(key, str(model) if model else None)
    known = gw()._known_models()
    return gw().JSONResponse({"success": True, **gw().quota_store.summary(key, known)})


async def cache_list(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    items = gw().cache_store.list_all()
    names = gw()._token_display_index()
    for it in items:
        kid = str(it.get("key_id") or "")
        info = names.get(kid)
        if info:
            if info.get("name"):
                it["key_name"] = info["name"]
            it["key_deleted"] = bool(info.get("deleted"))
    return {"stats": gw().cache_store.stats(), "items": items}


async def cache_one(request: Request, key: str, model: str) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().cache_store.peek(key, model)
    if not item:
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    return item


async def cache_arm(request: Request, key: str, model: str) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().cache_store.arm(key, model)
    if not item:
        return gw().JSONResponse({"error": "no cache for this key+model"}, status_code=404)
    return {"armed": True, "model": model, "key_id": item.get("key_id"), "chars": item.get("chars")}


async def cache_disarm(request: Request, key: str, model: str) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return {"disarmed": gw().cache_store.disarm(key, model)}


async def cache_clear(
    request: Request,
    key: str | None = None,
    key_id: str | None = None,
    model: str | None = None,
) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    if key_id is not None:
        kid_clean = key_id.strip().lower()
        if not gw().re.fullmatch(r"[0-9a-f]{16}", kid_clean):
            return gw().JSONResponse({"error": "invalid key_id"}, status_code=400)
        return {"removed": gw().cache_store.clear(model=model, key_id_val=kid_clean)}
    return {"removed": gw().cache_store.clear(key, model)}


async def api_token_list(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return {"success": True, "data": {"items": gw().token_store.list_all()}}


async def api_token_create(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except ClientDisconnect:
        raise
    except Exception:
        body = {}
    name = str((body or {}).get("name") or "friend").strip()
    item = gw().token_store.create(name)
    gw()._TOKEN_IDX_CACHE["at"] = 0.0
    return {"success": True, "data": item}


async def api_token_toggle(request: Request, token_id: int) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().token_store.toggle(token_id)
    if not item:
        return gw().JSONResponse({"success": False, "message": "密钥不存在"}, status_code=404)
    gw()._TOKEN_IDX_CACHE["at"] = 0.0
    return {"success": True, "data": item}


async def api_token_toggle_search(request: Request, token_id: int) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    item = gw().token_store.toggle_web_search(token_id)
    if not item:
        return gw().JSONResponse({"success": False, "message": "密钥不存在"}, status_code=404)
    return {"success": True, "data": item}


async def api_token_delete(request: Request, token_id: int) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    ok = gw().token_store.delete(token_id)
    gw()._TOKEN_IDX_CACHE["at"] = 0.0
    if not ok:
        return gw().JSONResponse({"success": False, "message": "密钥不存在"}, status_code=404)
    return {"success": True}


async def my_quota_api(request: Request) -> Response:
    if request.url.path == "/__gateway/my-quota" and not (
            gw()._is_admin_host(request) or gw()._local_admin(request)):
        return gw().admin_auth.missing()
    host = gw()._host_of(request)
    slug = gw()._slug_of(host)
    if slug and slug != gw().ADMIN_SLUG:
        allowed = gw()._allowed_slug()
        if allowed and slug != allowed:
            return gw()._slug_reject("该地址已失效，请向管理员获取最新地址。")
    reject = gw()._quick_guard(host, "POST", "v1/my-quota", request)
    if reject is not None:
        return reject
    try:
        body = await request.json()
    except ClientDisconnect:
        raise
    except Exception:
        body = {}
    key = str((body or {}).get("key") or gw()._api_key(request) or "").strip()
    tok = gw().token_store.verify(key)
    if not tok:
        return gw().JSONResponse({"success": False, "message": "密钥无效或已被禁用"}, status_code=401)
    known = await gw()._fetch_known_models()
    summary = gw().quota_store.summary(key, known)
    for m in summary.get("models") or []:
        m["cooldown_remaining"] = 0  # No gateway-wide model cooldown.
    kid = gw().quota_store.key_id(key)
    st = gw().log_store.stats(kid)
    return gw().JSONResponse(
        {
            "success": True,
            "name": tok.get("name") or "",
            "allow_web_search": bool(tok.get("allow_web_search", True)),
            "stats": st,
            **summary,
        }
    )
