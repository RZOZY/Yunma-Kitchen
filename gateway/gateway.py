"""保活网关 + 按 (API Key, 模型) 缓存 —— 解决 Cloudflare 100 秒超时与缓存串号。

位置：
    下游客户端 → CF / 本地直连 → 本网关 :3001 → aistudio-api :8080

一、保活（解决 CF 免费版 100 秒无数据 524）
    抗截断模式下上游生成期间一个字节都不发，实测首字 90~135 秒。
    非流式 chat/completions：先直等 GRACE 秒，超时立即回响应头，
        之后每 INTERVAL 秒发一个 "\\n"，上游完成后把完整 JSON 一次补上。
    流式 chat/completions：透传 SSE，等待期间每 INTERVAL 秒插 ": ping"。
    其他路径：纯透传。

二、缓存（按 key + 模型隔离）
    aistudio-api 只认一个内部 key，所有朋友到它那层都是同一身份，
    它的 response_cache 键只有 model、全局共享 —— 会串号。
    只有网关能同时看到下游真实 token 和 model，所以缓存做在这里：
        每个 (key, model) 保留最新一次成功响应的完整正文，新覆盖旧。
        默认只存不重放；重放必须显式 arm，一次性、带 TTL。

环境变量：
    GATEWAY_UPSTREAM   上游，默认 http://127.0.0.1:8080
    GATEWAY_GRACE      Streaming and non-streaming first response timeout (default 60s)
    GATEWAY_INTERVAL   心跳间隔秒数，默认 10（必须 < CF 的 100）
    GATEWAY_CACHE      缓存开关，默认开（见 cache_store.py）
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.requests import ClientDisconnect, HTTPConnection

_GATEWAY_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _GATEWAY_DIR.parent
# Ensure _REPO_ROOT precedes _GATEWAY_DIR so `import gateway.zy` resolves the package
# even when launched directly via `python gateway/gateway.py`.
_gw_str = str(_GATEWAY_DIR)
_root_str = str(_REPO_ROOT)
sys.path[:] = [p for p in sys.path if p not in (_gw_str, _root_str)]
sys.path.insert(0, _gw_str)
sys.path.insert(0, _root_str)

try:
    from dotenv import load_dotenv

    load_dotenv(_REPO_ROOT / ".env", override=False)
    load_dotenv(_GATEWAY_DIR / ".env", override=False)
except ImportError:
    pass

import cache_store
import log_store
import quota_store
import token_store
try:
    from gateway.zy import db as zy_db, admin_auth, vps_monitor
    from gateway.zy import discord_auth as zy_discord_auth
    from gateway.zy.request_origin import same_origin_write
    from gateway.zy.buckets import (
        MODEL_RETIRED_MESSAGE,
        RETIRED_GOOGLE_MODELS,
        is_google_family_model,
        is_retired_ai_studio_model,
        normalize_base_model as zy_normalize_base_model,
    )
    from gateway.zy.buckets import is_model_allowed as zy_is_model_allowed, resolve_bucket as zy_resolve_bucket
    from gateway.zy.ui_theme import LOGIN_ZY_HTML
except ModuleNotFoundError:
    from zy import db as zy_db, admin_auth, vps_monitor
    from zy import discord_auth as zy_discord_auth
    from zy.request_origin import same_origin_write
    from zy.buckets import (
        MODEL_RETIRED_MESSAGE,
        RETIRED_GOOGLE_MODELS,
        is_google_family_model,
        is_retired_ai_studio_model,
        normalize_base_model as zy_normalize_base_model,
    )
    from zy.buckets import is_model_allowed as zy_is_model_allowed, resolve_bucket as zy_resolve_bucket
    from zy.ui_theme import LOGIN_ZY_HTML
from urllib.parse import parse_qsl, urlencode

if __package__:
    from ._gw import facade as _facade
else:
    from _gw import facade as _facade

_facade.bind(__name__)
if __package__:
    from ._gw import (
        admin_session, config_helpers, edge_check, gateway_api,
        proxy_keepalive, quota_token_api, virtual_models,
    )
else:
    from _gw import (
        admin_session, config_helpers, edge_check, gateway_api,
        proxy_keepalive, quota_token_api, virtual_models,
    )

# Publish the original API, including private helpers used by integrations.
for _module in (config_helpers, admin_session, virtual_models, gateway_api, quota_token_api, proxy_keepalive):
    globals().update({name: getattr(_module, name) for name in _module.__all__})

SEGMENTED_PREFIX = "流式扛截断-"

UPSTREAM = os.getenv("GATEWAY_UPSTREAM", "http://127.0.0.1:8080").rstrip("/")
UPSTREAM_API_KEY = os.getenv("GATEWAY_UPSTREAM_API_KEY", "").strip()
UPSTREAM_ADMIN_PASSWORD = (
    os.getenv("GATEWAY_UPSTREAM_ADMIN_PASSWORD")
    or os.getenv("AISTUDIO_WEB_PASSWORD")
    or ""
).strip()
GRACE = float(os.getenv("GATEWAY_GRACE", "60"))
INTERVAL = float(os.getenv("GATEWAY_INTERVAL", "10"))

# 强制改写思考强度：off=删除该参数（让上游用默认），low/minimal/medium/high=强制该值
FORCE_THINKING = os.getenv("GATEWAY_FORCE_THINKING", "").strip().lower()

# 当天放行的朋友子域名 slug（改这个文件即生效，不用重启隧道）
SLUG_FILE = Path(
    os.getenv("GATEWAY_SLUG_FILE", str(_GATEWAY_DIR / "current-slug.txt"))
)
DOMAIN_SUFFIX = _normalize_domain_suffix(
    os.getenv("GATEWAY_DOMAIN_SUFFIX", ".example.com")
)
# 管理后台子域名，不受 slug 限制
ADMIN_SLUG = os.getenv("GATEWAY_ADMIN_SLUG", "admin").lower()
GATEWAY_ADMIN_HOST = (os.getenv("GATEWAY_ADMIN_HOST") or "").strip().lower()
GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN = os.getenv("GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", "1").strip() != "0"
PUBLIC_REQUIRE_PORTAL = os.getenv("GATEWAY_PUBLIC_REQUIRE_PORTAL", "").strip().lower() in {
    "1", "true", "yes", "on",
}
GATEWAY_PORT = int(os.getenv("GATEWAY_PORT", "3001"))
# 是否允许通过临时隧道（*.trycloudflare.com）进入管理后台（无自有域名时可设为 1）
QUICK_ALLOW_ADMIN = (
    os.getenv("GATEWAY_QUICK_ALLOW_ADMIN", "").strip().lower()
    in {"1", "true", "yes", "on"}
)

# 方案 B：朋友入口走 Cloudflare 临时域名（quick tunnel），管理后台仍用固定域名
QUICK_URL_FILE = Path(
    os.getenv("GATEWAY_QUICK_URL_FILE", str(_REPO_ROOT / "cloudflared" / "current-url.txt"))
)
QUICK_LOG_FILE = Path(
    os.getenv("GATEWAY_QUICK_LOG_FILE", str(_REPO_ROOT / "cloudflared" / "quick-gw.log"))
)
CLOUDFLARED_EXE = Path(
    os.getenv("GATEWAY_CLOUDFLARED_EXE", "cloudflared")
)
QUICK_TUNNEL_TARGET = f"http://127.0.0.1:{GATEWAY_PORT}"
_QUICK_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
_QUICK_PROC: subprocess.Popen[bytes] | None = None

_HOP = {
    "host", "content-length", "connection", "keep-alive", "transfer-encoding",
    "upgrade", "proxy-authenticate", "proxy-authorization", "te", "trailers",
    # httpx 已经把响应体解压了，再声称是 gzip 会让浏览器解压失败
    "content-encoding",
    "x-zy-include-upstream-meta", "x-upstream-physical-tokens", "x-upstream-retry-count",
}

class SecurityHeadersMiddleware:
    """Pure ASGI response-start hardening with disconnect containment."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        started = False

        async def send_headers(message):
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
                headers = list(message.get("headers") or [])
                present = {key.lower() for key, _ in headers}

                def add(name, value):
                    key = name.lower().encode("latin1")
                    if key not in present:
                        headers.append((key, value.encode("latin1")))
                        present.add(key)

                add("x-content-type-options", "nosniff")
                add("referrer-policy", "no-referrer")
                add("permissions-policy", "camera=(), microphone=(), geolocation=()")
                if _is_https_request(HTTPConnection(scope)):
                    add("strict-transport-security", "max-age=31536000")
                content_type = next((value.decode("latin1", "ignore").lower()
                                     for key, value in headers if key.lower() == b"content-type"), "")
                if message.get("status", 500) < 400 and content_type.startswith("text/html"):
                    add("cross-origin-opener-policy", "same-origin")
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_headers)
        except ClientDisconnect:
            if not started:
                await Response(status_code=499, headers=admin_auth.NO_STORE)(scope, receive, send_headers)


app = FastAPI(title="relay-keepalive-gateway", openapi_url=None, docs_url=None, redoc_url=None)
app.state.get_upstream_api_key = lambda: UPSTREAM_API_KEY
# Only the outer middleware can handle disconnects after a stream has started.
app.add_middleware(edge_check.PublicDomainGuard)
app.add_middleware(SecurityHeadersMiddleware)
run_edge_check = edge_check.run_edge_check
app.get("/__zy/admin/edge-check")(edge_check.admin_edge_check)
_client: httpx.AsyncClient | None = None

_stats = {
    "requests": 0,
    "keepalive_nonstream": 0,
    "keepalive_stream": 0,
    "ping_sent": 0,
    "passthrough": 0,
    "cache_replay": 0,
    "cache_saved": 0,
}


_lottery_ticker_task: asyncio.Task[None] | None = None
_shutting_down = False
_inflight_ops: dict[object, str] = {}


def _shutdown_settle_seconds() -> float:
    try:
        return max(0.0, min(5.0, float(os.getenv("GATEWAY_SHUTDOWN_SETTLE_SEC", "5"))))
    except ValueError:
        return 5.0


def begin_drain() -> None:
    global _shutting_down
    _shutting_down = True


def _drain_response() -> JSONResponse:
    return _oa_error(503, "网关正在平滑重启，请数秒后重试", "api_error", {"Retry-After": "5"})


async def _v1_my_quota(request: Request) -> Response:
    if _shutting_down:
        return _drain_response()
    return await my_quota_api(request)


class _DrainingServer(uvicorn.Server):
    def handle_exit(self, sig, frame):
        begin_drain()
        super().handle_exit(sig, frame)


_GEMINI_GEN_RE = re.compile(
    r"^(?:v1/)?v1beta/(.+):(generateContent|streamGenerateContent)$",
)
_CN_ERROR_HINTS = [
    ("high demand", "上游模型繁忙，请稍后重试"),
    ("rate limit", "触发上游限流，请稍后重试"),
    ("too many requests", "请求过于频繁，请稍后重试"),
    ("quota", "上游额度不足，请联系管理员"),
    ("overload", "上游服务过载，请稍后重试"),
    ("unavailable", "上游服务暂时不可用，请稍后重试"),
    ("deadline", "上游响应超时，请重试"),
    ("timed out", "上游响应超时，请重试"),
    ("timeout", "上游响应超时，请重试"),
    ("unauthorized", "上游认证失败，请联系管理员"),
    ("prohibited_content", "触发上游内容拦截，请调整预设或措辞"),
    ("model turn", "预设末尾不能是 model 轮次，请检查预填充设置"),
    ("only works in thinking mode", "该模型必须开启思考模式，请调高思考强度"),
    ("location is not supported", "当前出口地区不受支持，请联系管理员"),
    ("region not supported", "当前出口地区不受支持，请联系管理员"),
    ("invalid argument", "请求包含无效参数，请检查预设或附加参数"),
    ("permission", "上游权限不足，请联系管理员"),
    ("invalid api key", "上游密钥无效，请联系管理员"),
    ("invalid token", "密钥无效或已被停用，请联系管理员"),
    ("not found", "上游模型不存在"),
    ("internal", "上游内部错误，请稍后重试"),
]
CACHE_SUFFIXES = ("-缓存", "-cache")
_MODELS_CACHE: dict[str, Any] = {}
_MODEL_REFRESH_TASKS: dict[str, asyncio.Task] = {}
LOGIN_HTML = LOGIN_ZY_HTML
_LOGIN_FAILS: dict[str, list[float]] = {}
_LOGIN_MAX_FAILS = 5
_LOGIN_WINDOW = 300.0
_LOCAL_PROXY_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_TRUSTED_PROXY_NETS: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
for _raw_cidr in (os.getenv("GATEWAY_TRUSTED_PROXIES") or "").split(","):
    _item = _raw_cidr.strip()
    if not _item:
        continue
    try:
        _TRUSTED_PROXY_NETS.append(ipaddress.ip_network(_item, strict=False))
    except ValueError:
        pass
_ADMIN_SESSIONS: dict[str, float] = {}
_ADMIN_COOKIE = "gw_admin"
_ADMIN_CSRF_COOKIE = "gw_csrf"
_ADMIN_TTL = 7 * 86400
_EPHEMERAL_SECRET = secrets.token_bytes(32)
_ACTIVE_QUICK_LOG: Path | None = None
_ADMIN_QUOTA_FLOOR = 500_000_000_000
_ADMIN_QUOTA_TARGET = 5_000_000_000_000
_TOKEN_IDX_CACHE: dict[str, Any] = {"at": 0.0, "data": {}}
_SEARCH_TOOL_TYPES = frozenset(
    {
        "google_search",
        "google_search_retrieval",
        "web_search",
        "google_search_and_image_search",
        "image_search",
    }
)
_SEARCH_NATIVE_KEYS = (
    "googleSearch",
    "google_search",
    "googleSearchRetrieval",
    "google_search_retrieval",
)
# Preserve registration order, including stacked decorators.
app.on_event("startup")(_startup)
app.on_event("shutdown")(_shutdown)
for _catalog_path in ("/v1/models", "/v1beta/models"):
    app.api_route(_catalog_path, methods=["GET", "HEAD"])(list_models)
    app.api_route(_catalog_path + "/", methods=["GET", "HEAD"])(list_models)
app.get("/login")(custom_login_page)
app.get("/portal-{portal_token}/login")(portal_login_page)
app.get("/portal-{portal_token}")(portal_login_page)
app.post("/__gateway/login")(gateway_login)
app.post("/__gateway/logout")(gateway_logout)
app.get("/__gateway/slug")(slug_get)
app.post("/__gateway/slug")(slug_set)
app.get("/__gateway/quick-url")(quick_url_get)
app.post("/__gateway/quick-url/rotate")(quick_url_rotate)
app.get("/__gateway/quota/model-defaults")(quota_model_defaults_get)
app.post("/__gateway/quota/model-defaults")(quota_model_defaults_set)
app.get("/__gateway/quota/keys")(quota_keys)
app.get("/__gateway/quota")(quota_get)
app.post("/__gateway/quota/default")(quota_set_default)
app.post("/__gateway/quota/model")(quota_set_model)
app.post("/__gateway/quota/reset")(quota_reset)
app.get("/__gateway/logs")(logs_api)
app.get("/admin")(native_admin_page)
app.get("/healthz")(gateway_liveness)
app.get("/health")(gateway_liveness)
app.get("/__gateway/health")(health)
app.get("/__gateway/access-info")(gateway_access_info)
app.get("/__gateway/upstream/status")(gateway_upstream_status)
app.get("/__gateway/debug")(debug_host)
app.get("/__gateway/cache")(cache_list)
app.get("/__gateway/cache/one")(cache_one)
app.post("/__gateway/cache/arm")(cache_arm)
app.post("/__gateway/cache/disarm")(cache_disarm)
app.delete("/__gateway/cache")(cache_clear)
app.get("/api/token/")(api_token_list)
app.post("/api/token/")(api_token_create)
app.post("/api/token/{token_id}/toggle")(api_token_toggle)
app.post("/api/token/{token_id}/toggle-search")(api_token_toggle_search)
app.delete("/api/token/{token_id}")(api_token_delete)
app.post("/v1/my-quota")(_v1_my_quota)
app.post("/__gateway/my-quota")(my_quota_api)
app.get("/__zy/admin/ssh-sso")(zy_admin_ssh_sso)


try:
    from gateway.zy.routes import build_zy_router as _build_zy_router
except ModuleNotFoundError:
    from zy.routes import build_zy_router as _build_zy_router

_admin_auth = admin_auth.AdminAuth(sys.modules[__name__])
app.on_event("startup")(_admin_auth.warm_public_guard)
require_stepup = _admin_auth.require_stepup

app.include_router(
    _build_zy_router(
        is_admin_entry=_is_admin_entry,
        is_admin_host=_is_admin_host,
        require_stepup=require_stepup,
        admin_oauth_callback=_admin_auth.discord_callback,
        get_http_client=lambda: _client,
        require_admin_api=_require_admin_api,
        admin_cookie_ok=_admin_cookie_ok,
        get_admin_csrf=lambda req: _extract_cookie(req, _ADMIN_CSRF_COOKIE),
        get_upstream_url=lambda: UPSTREAM,
        get_upstream_admin_token=_upstream_admin_token,
        is_https_request=_is_https_request,
        get_client_ip=_client_ip,
        get_quick_url=_read_quick_url,
    )
)

# The catch-all must follow every concrete route.
app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
)(proxy)


if __name__ == "__main__":
    if "--edge-check" in sys.argv:
        report = asyncio.run(run_edge_check())
        print(json.dumps(report, ensure_ascii=False))
        sys.exit(0 if report["ok"] else 1)

    bind_host = os.getenv("GATEWAY_HOST", "127.0.0.1").strip() or "127.0.0.1"
    ts_ips, lan_ips = _collect_local_ips()
    print(f"[gateway] admin console: http://127.0.0.1:{GATEWAY_PORT}/admin", flush=True)
    if bind_host == "0.0.0.0":
        for ip in ts_ips + lan_ips:
            print(f"[gateway] admin console (network): http://{ip}:{GATEWAY_PORT}/admin", flush=True)

    config = uvicorn.Config(
        app,
        host=bind_host,
        port=GATEWAY_PORT,
        log_level=os.getenv("GATEWAY_LOG_LEVEL", "info"),
        access_log=False,
        timeout_graceful_shutdown=int(os.getenv("GATEWAY_GRACEFUL_SHUTDOWN_SEC", "55")),
    )
    _DrainingServer(config).run()
