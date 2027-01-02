"""FastAPI application entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import sys
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from aistudio_api.application import request_log
from aistudio_api.application.api_service_gemini import classify_gemini_error_payload
from aistudio_api.application.tier_reconcile import TierProbe
from aistudio_api.config import ensure_web_password_initialized, settings
from aistudio_api.infrastructure.account import account_store as _account_store_mod
from aistudio_api.infrastructure.gateway.client import AIStudioClient
from aistudio_api.infrastructure.gateway.egress_gate import (
    egress_blocked,
    require_egress,
)
from aistudio_api.infrastructure.gateway.model_defaults import (
    get_configured_logging_settings,
)
from aistudio_api.infrastructure.utils.logger import (
    dump_request_exchange,
    get_log_level,
    get_logger,
    is_dump_requests_enabled,
    is_dump_to_file_enabled,
    setup_logging,
)

from .dependencies import require_api_key, require_web_auth
from .routes_accounts import router as accounts_router
from .routes_gemini import router as gemini_router
from .routes_models import router as models_router
from .routes_openai import router as openai_router, stop_catalog_refresh
from .routes_system import (
    protected_router as system_protected_router,
    public_router as system_public_router,
)
from .state import runtime_state

if TYPE_CHECKING:
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.application.rotator_models import AccountStats
    from aistudio_api.infrastructure.account.account_store import (
        AccountMeta,
        AccountStore,
    )

_log_cfg = get_configured_logging_settings()
setup_logging(str(_log_cfg.get("level", "INFO")))
logger = get_logger("server")

IDLE_AUTH_PROBE_INTERVAL_SEC = 300.0


def _probe_client(*, follow_redirects: bool = False) -> httpx.AsyncClient:
    async def check_request(_request: httpx.Request) -> None:
        # Email probes can issue follow-up requests and follow redirects.
        require_egress()

    return httpx.AsyncClient(
        timeout=8.0, proxy=settings.proxy_url, trust_env=not bool(settings.proxy_url),
        follow_redirects=follow_redirects, event_hooks={"request": [check_request]},
    )


TIER_RECONCILE_INTERVAL_SEC = 21600.0
TIER_RECONCILE_BATCH = 2
TIER_RECONCILE_STAGGER_SEC = 2.5


async def run_idle_auth_probe_once(
    account_store: AccountStore, rotator: AccountRotator, *, idle_threshold_sec: float = 3600.0
) -> None:
    """The five-minute patrol also collects benefit evidence from its auth RPC."""
    await _probe_healthy_accounts(account_store, rotator, idle_threshold_sec=idle_threshold_sec)


async def run_tier_reconcile_once(
    account_store: AccountStore, rotator: AccountRotator, *, after_id: str | None = None,
) -> str | None:
    """Return a round-robin cursor so inconclusive probes cannot starve the pool."""
    return await _probe_healthy_accounts(account_store, rotator, after_id=after_id)


async def _probe_healthy_accounts(
    account_store: AccountStore, rotator: AccountRotator, *,
    idle_threshold_sec: float | None = None, after_id: str | None = None,
) -> str | None:
    from aistudio_api.infrastructure.account.cookie_parser import (
        load_cookies_from_auth_file,
        probe_account_benefit_strict,
    )

    if not _account_store_mod.is_primary_write_allowed() or egress_blocked() or rotator.region_emergency_stop:
        return after_id
    rows = rotator.get_account_rows()
    accounts = account_store.list_accounts()
    if after_id:
        start = next((i + 1 for i, acc in enumerate(accounts) if acc.id == after_id), 0)
        accounts = accounts[start:] + accounts[:start]
    full_pool = idle_threshold_sec is None

    def eligible(account: AccountMeta, stats: AccountStats | None) -> bool:
        if not account.enabled or not stats or not stats.is_available():
            return False
        now = time.time()
        if any(m.cooldown_until > now for m in stats.daily_models.values()):
            return False
        if idle_threshold_sec is None:
            checked = account.tier_checked_at
            return checked is None or now - checked >= TIER_RECONCILE_INTERVAL_SEC
        last = max(stats.last_auth_verified_at, stats.last_success_ts)
        return last <= 0 or now - last >= idle_threshold_sec

    attempts = 0
    stagger = 0.0
    async with _probe_client() as client:
        for acc in accounts:
            if full_pool and attempts >= TIER_RECONCILE_BATCH:
                break
            if not acc.enabled or rows.get(acc.id, {}).get("health_state") != "healthy":
                continue
            try:
                stats = rotator.get_account_stats(acc.id)
                if not eligible(acc, stats):
                    continue
                path = account_store.get_auth_path(acc.id)
                if not path:
                    continue
                if stagger:
                    await asyncio.sleep(stagger)
                    stagger = 0.0
                if not _account_store_mod.is_primary_write_allowed() or egress_blocked() or rotator.region_emergency_stop:
                    break
                if account_store.get_account(acc.id) is not acc or not eligible(acc, stats):
                    continue
                cookies = load_cookies_from_auth_file(path)
                if not cookies:
                    continue
                probe = TierProbe.start(acc)
                attempts += 1
                after_id = acc.id
                stagger = TIER_RECONCILE_STAGGER_SEC if full_pool else 1.0
                result = await probe_account_benefit_strict(cookies, auth_user=probe.auth_user, client=client)
                if not _account_store_mod.is_primary_write_allowed() or result.reason == "egress_blocked":
                    break
                if not probe.current(account_store):
                    continue
                if not result.alive and result.status_code in (401, 403):
                    rotator.record_session_expired(acc.id, reason="闲置静默真验权发现登录态已失效" if not full_pool else "tier_probe_unauthenticated")
                elif result.alive and 200 <= result.status_code < 300:
                    rotator.mark_auth_verified(acc.id)
                    if result.status_code == 200:
                        probe.apply(account_store, rotator, result.confirmed_tier)
            except Exception as exc:
                logger.debug("Account %s benefit probe failed (%s)", acc.id, type(exc).__name__)
    return after_id


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 真实服务运行时确保管理密码已初始化（fail-closed）；pytest 环境下保持
    # settings.web_password 默认值，避免依赖“未设密码”的既有单测被意外改写。
    if "pytest" not in sys.modules:
        ensure_web_password_initialized(settings)

    from aistudio_api.infrastructure.waa.daemon import (
        ensure_signer_ready,
        stop_signer_daemon,
    )

    # 启动时预热本地 WAA IPC 签名子进程
    await ensure_signer_ready()

    # 安装 HTTP/2 PING 心跳：上游对空闲连接约 125 秒超时，
    # 工具包裹模式等待首字节会踩线，靠 PING 帧保活。
    try:
        from aistudio_api.infrastructure.gateway import h2_heartbeat

        h2_heartbeat.install()
    except Exception as exc:
        logger.warning("安装 HTTP/2 心跳失败: %s", exc)

    # 恢复持久化的请求历史（重启不丢）
    try:
        from aistudio_api.application import request_log

        request_log.load()
    except Exception as exc:
        logger.warning("加载请求历史失败: %s", exc)

    # 恢复「按模型重放缓存」
    try:
        from aistudio_api.application import response_cache

        response_cache.load()
    except Exception as exc:
        logger.warning("加载响应缓存失败: %s", exc)

    # 恢复 OpenAI 工具调用 thoughtSignature 缓存（重启不丢失签名）
    try:
        from aistudio_api.application import openai_compat

        openai_compat.load_tool_cache()
    except Exception as exc:
        logger.warning("加载工具签名缓存失败: %s", exc)

    from aistudio_api.application.account_rotator import init_rotator
    from aistudio_api.application.account_service import AccountService
    from aistudio_api.infrastructure.account.account_store import AccountStore

    client = AIStudioClient()
    runtime_state.client = client

    # 初始化账号管理服务
    account_store = AccountStore()
    account_service = AccountService(account_store)
    runtime_state.account_service = account_service

    # 初始化黏性账号调度器
    rotator = init_rotator(account_store)
    runtime_state.rotator = rotator

    active_auth_path = account_store.get_active_auth_path()
    if active_auth_path is not None:
        await client.switch_auth(str(active_auth_path))
    logger.info(
        "服务启动完成: port=%d, 账号数=%d",
        settings.port,
        len(account_store.list_accounts()),
    )
    logger.debug(
        "账号列表: %s",
        [
            f"{a.id}(u/{a.auth_user},tier={a.tier},enabled={a.enabled})"
            for a in account_store.list_accounts()
        ],
    )

    async def _auto_refresh_tiers() -> None:
        # This background task can start before the gateway verifies its first route.
        while egress_blocked():
            if "pytest" in sys.modules:
                return
            await asyncio.sleep(5)
        if not _account_store_mod.is_primary_write_allowed():
            return
        from aistudio_api.infrastructure.account.cookie_parser import (
            load_cookies_from_auth_file,
            probe_account_email,
            verify_makersuite_auth,
        )

        all_accounts = [a for a in account_store.list_accounts() if getattr(a, "enabled", True)]
        if all_accounts:
            sem_health = asyncio.Semaphore(1)
            health_started = False
            async with _probe_client() as health_client:

                async def _probe_health(acc_item):
                    nonlocal health_started
                    apath_h = account_store.get_auth_path(acc_item.id)
                    if not apath_h:
                        return
                    async with sem_health:
                        if health_started and "pytest" not in sys.modules:
                            await asyncio.sleep(1.2)
                        if not _account_store_mod.is_primary_write_allowed() or egress_blocked():
                            return
                        health_started = True
                        try:
                            cdict_h = load_cookies_from_auth_file(apath_h)
                            if not cdict_h:
                                return
                            cid_h = getattr(acc_item, "cookie_id", None) or ""
                            alive_h, code_h, reason_h = await verify_makersuite_auth(
                                cdict_h,
                                auth_user=getattr(acc_item, "auth_user", "0") or "0",
                                client=health_client,
                            )
                            if not _account_store_mod.is_primary_write_allowed():
                                return
                            if not account_service.is_cookie_generation_current(acc_item.id, cid_h):
                                return
                            if alive_h and 200 <= code_h < 300:
                                rotator.mark_auth_verified(acc_item.id)
                            elif not alive_h and code_h in (401, 403):
                                rotator.record_session_expired(
                                    acc_item.id, reason="启动检查发现登录态已失效"
                                )
                                logger.warning(
                                    "启动探活发现账号 %s 登录态已失效 (HTTP %s/%s)，已标记需重登",
                                    acc_item.id,
                                    code_h,
                                    reason_h,
                                )
                        except Exception:
                            pass

                await asyncio.gather(*(_probe_health(a) for a in all_accounts))

        # The periodic, bounded sweep replaces the old unbounded three-day refresh.
        missing = [a for a in all_accounts if not a.email]
        if not missing:
            return
        async with _probe_client(follow_redirects=True) as client:
            for index, acc in enumerate(missing):
                if index and "pytest" not in sys.modules:
                    await asyncio.sleep(1.2)
                if not _account_store_mod.is_primary_write_allowed() or egress_blocked():
                    return
                try:
                    probe = TierProbe.start(acc)
                    cookies = load_cookies_from_auth_file(account_store.get_auth_path(acc.id))
                    if cookies:
                        email = await probe_account_email(cookies, auth_user=probe.auth_user, client=client)
                        if email and _account_store_mod.is_primary_write_allowed() and probe.current(account_store):
                            account_store.update_account_email(acc.id, email)
                except Exception as exc:
                    logger.debug("Account %s email probe failed (%s)", acc.id, type(exc).__name__)

    async def _idle_auth_probe_loop() -> None:
        cursor = None
        while "pytest" not in sys.modules:
            await asyncio.sleep(IDLE_AUTH_PROBE_INTERVAL_SEC)
            try:
                cursor = await run_tier_reconcile_once(account_store, rotator, after_id=cursor)
            except Exception:
                logger.exception("Periodic tier reconciliation failed")
            try:
                await run_idle_auth_probe_once(account_store, rotator)
            except Exception:
                logger.exception("闲置验权巡检失败")

    tier_task = asyncio.create_task(_auto_refresh_tiers())
    idle_task = asyncio.create_task(_idle_auth_probe_loop())

    try:
        yield
    finally:
        await stop_catalog_refresh()
        tier_task.cancel()
        idle_task.cancel()
        await asyncio.gather(tier_task, idle_task, return_exceptions=True)
    logger.info("正在关闭服务")
    # 关闭前把请求历史与工具签名缓存刷盘，避免丢掉最后几秒的记录
    try:
        from aistudio_api.application import request_log

        request_log.save(force=True)
        logger.info("请求历史已保存: %s", request_log.storage_path())
    except Exception as exc:
        logger.warning("保存请求历史失败: %s", exc)
    try:
        from aistudio_api.application import openai_compat

        openai_compat.save_tool_cache(force=True)
    except Exception as exc:
        logger.warning("保存工具签名缓存失败: %s", exc)
    if client:
        try:
            await client.close()
        except Exception as e:
            logger.debug("关闭客户端异常: %s", e)
    await stop_signer_daemon()
    runtime_state.client = None
    runtime_state.account_service = None
    runtime_state.rotator = None


app = FastAPI(
    title="AI Studio API",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# CORS：SillyTavern 等前端插件从别的端口（如 8000）调用本服务时需要跨域许可。
# 用 Bearer token 鉴权，不依赖 Cookie，所以不需要 allow_credentials。
#
# 安全策略：
# - 显式配置 AISTUDIO_CORS_ORIGINS 且不为 "*" 时，按配置白名单放行；
# - 默认（未配置或配置为 "*"）仅对推理/健康路由（/v1/、/v1beta/、/health）保留
#   allow_origins=["*"]，管理控制台路由（/api/、/config、/api-keys、/accounts、
#   /upstreams、/stats、/rotation、/auth/ 等）禁止通配跨域，仅允许同源。
_CORS_PUBLIC_PATHS = ("/v1/", "/v1beta/", "/health")


def _is_public_cors_path(path: str) -> bool:
    return path.startswith(_CORS_PUBLIC_PATHS) or path in ("/v1", "/v1beta")


def _is_same_origin_request(origin: str, scope: dict, headers: dict[str, str]) -> bool:
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    request_scheme = (
        (headers.get("x-forwarded-proto") or "").split(",")[0].strip()
        or scope.get("scheme", "http")
    ).lower()
    host = (headers.get("host") or "").strip().lower()
    if not host:
        return False
    return parsed.scheme.lower() == request_scheme and parsed.netloc.lower() == host


class _AdminOriginRestrictedCORSMiddleware:
    """默认 CORS 策略：公共推理路由放通 "*"，管理路由仅允许同源。

    跨域 OPTIONS 预检直接返回 403，且不回传 Access-Control-Allow-Origin: *。
    """

    def __init__(self, app):
        self.app = app
        self._public_cors = CORSMiddleware(
            app,
            allow_origins=["*"],
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["*"],
            max_age=86400,
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if _is_public_cors_path(path):
            await self._public_cors(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        origin = (headers.get("origin") or "").strip()
        method = (scope.get("method") or "GET").upper()

        if method == "OPTIONS":
            if not origin:
                await self.app(scope, receive, send)
                return
            if _is_same_origin_request(origin, scope, headers):
                response = JSONResponse(
                    content={"ok": True},
                    status_code=200,
                    headers={
                        "Access-Control-Allow-Origin": origin,
                        "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
                        "Access-Control-Allow-Headers": headers.get(
                            "access-control-request-headers", "*"
                        )
                        or "*",
                        "Access-Control-Max-Age": "86400",
                        "Vary": "Origin",
                    },
                )
                await response(scope, receive, send)
                return
            # 跨域预检：拒绝，不返回任何 CORS 许可头。
            response = JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "code": 403,
                        "message": "管理控制台接口禁止跨域访问",
                    }
                },
            )
            await response(scope, receive, send)
            return

        if origin and _is_same_origin_request(origin, scope, headers):

            async def send_with_same_origin(message):
                if message["type"] == "http.response.start":
                    raw_headers = list(message.get("headers", []))
                    raw_headers.append(
                        (b"access-control-allow-origin", origin.encode("latin-1"))
                    )
                    raw_headers.append((b"vary", b"Origin"))
                    message = {**message, "headers": raw_headers}
                await send(message)

            await self.app(scope, receive, send_with_same_origin)
            return

        # 跨域简单请求不附加任何 Access-Control-Allow-Origin 头，浏览器会阻止读取。
        await self.app(scope, receive, send)


_cors_origins = [
    o.strip()
    for o in (os.getenv("AISTUDIO_CORS_ORIGINS") or "").split(",")
    if o.strip()
]
if _cors_origins and "*" not in _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_origin_regex=os.getenv("AISTUDIO_CORS_ORIGIN_REGEX") or None,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
        max_age=86400,
    )
else:
    app.add_middleware(_AdminOriginRestrictedCORSMiddleware)
app.include_router(system_public_router)
app.include_router(system_protected_router, dependencies=[Depends(require_web_auth)])
app.include_router(
    accounts_router, prefix="/api", dependencies=[Depends(require_web_auth)]
)


async def _reject_accounts_html(request: Request) -> None:
    if request.method == "GET" and request.url.path in ("/accounts", "/accounts/"):
        accept = request.headers.get("accept", "").lower()
        if "text/html" in accept and "application/json" not in accept:
            raise StarletteHTTPException(status_code=404)


app.include_router(
    accounts_router, dependencies=[Depends(require_web_auth), Depends(_reject_accounts_html)]
)


async def _require_catalog_model(request: Request) -> None:
    from aistudio_api.application.gggateway_catalog import (
        RETIRED_MODEL_MESSAGE,
        is_excluded_upstream_model,
    )
    from aistudio_api.application.model_alias import split_model_alias

    model_path = request.path_params.get("model_path")
    if model_path is not None:
        real_model, _ = split_model_alias(model_path.strip())
        if is_excluded_upstream_model(real_model):
            raise HTTPException(400, detail={
                "type": "model_retired",
                "message": RETIRED_MODEL_MESSAGE,
            })


app.include_router(gemini_router, dependencies=[Depends(require_api_key), Depends(_require_catalog_model)])
app.include_router(models_router, dependencies=[Depends(require_api_key)])
app.include_router(openai_router, dependencies=[Depends(require_api_key)])


@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    code, msg, status_str = classify_gemini_error_payload(exc)
    log = logger.error if code >= 500 else logger.warning if code in (401, 403, 429) else logger.info
    log("HTTP %d: path=%s, message=%s", code, _request.url.path, msg)
    return JSONResponse(
        status_code=code,
        content={
            "error": {
                "code": code,
                "message": msg,
                "status": status_str,
            }
        },
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    code, msg, status_str = 400, str(exc), "INVALID_ARGUMENT"
    logger.warning("请求参数校验失败: path=%s, error=%s", _request.url.path, exc)
    return JSONResponse(
        status_code=code,
        content={
            "error": {
                "code": code,
                "message": msg,
                "status": status_str,
            }
        },
    )


def _is_generation_log_path(path: str, method: str = "POST") -> bool:
    """仅记录实际生成/决策请求，避免 /v1/models、OPTIONS、:countTokens 等元数据接口污染请求历史。"""
    return request_log.is_generation_request(method, path)


def _detect_request_source(request: Request) -> str:
    """区分来自中转站（Tailscale / X-Relay-Source）与本地直连的请求。"""
    return request_log.detect_request_source(request.headers)


def _attributed_account(
    slot: list[str | None] | None = None,
) -> tuple[str | None, str | None, str | None]:
    """优先取当前请求上下文绑定的账号，避免并发切号后按全局活跃账号误归因。"""
    acc_id, email, tier = request_log.get_request_account(slot)
    if acc_id is not None or email is not None:
        return acc_id, email, tier
    active_acc = (
        runtime_state.account_service.get_active_account()
        if runtime_state.account_service
        else None
    )
    if active_acc is None:
        return None, None, None
    return (
        active_acc.id,
        getattr(active_acc, "email", None),
        getattr(active_acc, "tier", None),
    )


@app.middleware("http")
async def logging_and_dump_middleware(request, call_next):
    """统一请求生命周期日志与请求转储 (DEBUG) 中间件。"""

    start_time = time.perf_counter()
    path = request.url.path
    from aistudio_api.application import response_cache
    credential = (request.headers.get("authorization") or request.headers.get("x-goog-api-key")
                  or request.headers.get("x-api-key") or request.query_params.get("key", ""))
    session_key = request.headers.get("x-session-id", "")
    if path not in ("/v1/models", "/v1beta/models"):
        response_cache.bind_scope(_attributed_account(None)[0], credential, session_key)

    is_gen_api = _is_generation_log_path(path, request.method)
    console_dump = is_dump_requests_enabled()
    file_dump = is_dump_to_file_enabled()
    dump_enabled = console_dump or file_dump

    dump_args = {}
    req_model: str | None = None
    if path.startswith("/v1beta/models/"):
        req_model = path.removeprefix("/v1beta/models/").split(":", 1)[0] or None
    elif path == "/v1beta/decisions":
        req_model = "gemini-decision-1"

    # 请求列表用的轻量元数据（不落盘、不含正文）
    log_stream = "streamGenerateContent" in path
    log_channel = "Gemini"
    _ua = (request.headers.get("user-agent") or "")[:200]
    _prompt_chars = None
    if dump_enabled or path.startswith("/v1/chat/completions"):
        try:
            body = (await request.body()).decode("utf-8", "replace")
        except Exception:
            body = "(failed to read request body)"
        if path.startswith("/v1/chat/completions"):
            match = re.search(r'"model"\s*:\s*"([^"]{1,120})"', body)
            if match:
                req_model = match.group(1).removeprefix("models/")
            log_stream = bool(re.search(r'"stream"\s*:\s*true', body))
            log_channel = "OpenAI"
            _prompt_chars = sum(len(m) for m in re.findall(r'"content"\s*:\s*"([^"]*)"', body))
        if dump_enabled:
            dump_args = {
                "req_id": f"req_{secrets.token_hex(4)}", "method": request.method, "url": str(request.url),
                "client": f"{request.client.host}:{request.client.port}" if request.client else "unknown",
                "headers": dict(request.headers), "query_params": dict(request.query_params),
                "body_text": body, "model": req_model, "emit_console": console_dump,
            }

    trace = request_log.GenerationTrace(count_bindings=path == "/v1beta/decisions")
    trace_token = request_log.generation_trace.set(trace if is_gen_api else None)
    acct_token, acct_slot = request_log.begin_request_account()
    try:
        response = await call_next(request)
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start_time) * 1000
        acc_id, acc_email, acc_tier = _attributed_account(acct_slot)
        active_acc = (
            runtime_state.account_service.get_active_account()
            if runtime_state.account_service
            else None
        )
        if is_gen_api:
            request_log.record(
                method=request.method,
                path=path,
                model=req_model,
                status=500,
                **request_log.upstream_fields(trace),
                duration_ms=elapsed_ms,
                account=acc_email,
                tier=acc_tier,
                stream=log_stream,
                channel=log_channel,
                error=str(exc)[:300],
                source=_detect_request_source(request),
            )
        if dump_enabled:
            dump_request_exchange(
                **dump_args,
                status_code=500,
                elapsed_ms=elapsed_ms,
                response_text=f"Internal Server Error (Exception: {exc})",
                account_id=acc_id or (active_acc.id if active_acc else None),
                auth_user=active_acc.auth_user if active_acc else None,
                error_detail=str(exc),
            )
        else:
            logger.error(
                "HTTP %s %s -> 500 (%.1fms, %s)",
                request.method,
                path,
                elapsed_ms,
                exc,
            )
        raise exc
    finally:
        request_log.end_request_account(acct_token)
        request_log.generation_trace.reset(trace_token)

    elapsed_ms = (time.perf_counter() - start_time) * 1000
    content_type = response.headers.get("content-type", "")
    is_event_stream = "text/event-stream" in content_type
    is_streaming_resp = (
        is_event_stream or response.headers.get("x-accel-buffering", "").lower() == "no"
    )
    _buffered_resp_text = None
    if is_gen_api:
        is_streaming_resp = is_event_stream
        _buffered_resp_text = await request_log.log_generation_response(
            response, trace=trace, elapsed_ms=elapsed_ms, account=lambda: _attributed_account(acct_slot),
            include_upstream_meta=request.headers.get("X-Zy-Include-Upstream-Meta") == "1",
            session_key=session_key, credential=credential, method=request.method, path=path,
            model=req_model, stream=log_stream, channel=log_channel, prompt_chars=_prompt_chars,
            user_agent=_ua, source=_detect_request_source(request),
        )

    if dump_enabled:
        req_acc_id, _, _ = _attributed_account(acct_slot)
        active_acc = (
            runtime_state.account_service.get_active_account()
            if runtime_state.account_service
            else None
        )
        req_acc_id = req_acc_id or (active_acc.id if active_acc else None)
        dump_args.update(
            account_id=req_acc_id, auth_user=active_acc.auth_user if active_acc else None,
            status_code=response.status_code, response_headers=dict(response.headers),
            is_stream=is_event_stream,
        )

        if is_streaming_resp:
            orig_iterator = response.body_iterator
            captured_chunks: list[bytes] = []
            captured_size = 0
            max_capture_bytes = 512 * 1024

            async def _tee_stream():
                nonlocal captured_size
                stream_err: str | None = None
                try:
                    async for chunk in orig_iterator:
                        raw_chunk = (
                            chunk
                            if isinstance(chunk, bytes)
                            else str(chunk).encode("utf-8")
                        )
                        if captured_size < max_capture_bytes:
                            remaining = max_capture_bytes - captured_size
                            captured_chunks.append(raw_chunk[:remaining])
                            captured_size += len(raw_chunk[:remaining])
                        yield chunk
                except Exception as stream_exc:
                    stream_err = str(stream_exc)
                    raise
                finally:
                    total_ms = (time.perf_counter() - start_time) * 1000
                    resp_text = b"".join(captured_chunks).decode(
                        "utf-8", errors="replace"
                    )
                    dump_request_exchange(
                        **dump_args, elapsed_ms=total_ms, error_detail=stream_err,
                        response_text=resp_text or "(empty stream)",
                    )

            response.body_iterator = _tee_stream()
        else:
            if _buffered_resp_text is not None:
                resp_text = _buffered_resp_text
            else:
                try:
                    chunks = [chunk async for chunk in response.body_iterator]
                    resp_bytes = b"".join(chunks)
                    resp_text = resp_bytes.decode("utf-8", errors="replace")

                    async def _replay_iterator():
                        for c in chunks:
                            yield c

                    response.body_iterator = _replay_iterator()
                except Exception:
                    resp_text = "(failed to read response body)"

            dump_request_exchange(**dump_args, elapsed_ms=elapsed_ms, response_text=resp_text)
    if not console_dump:
        logger.info("HTTP %s %s -> %d (%.1fms)", request.method, path, response.status_code, elapsed_ms)

    if path.startswith(("/accounts", "/api/accounts")):
        response.headers.add_vary_header("Accept")
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.get("/api/requests")
async def list_request_log(
    _guard: None = Depends(require_web_auth),
    limit: int = 1000,
    after_id: int = 0,
    cycle: str | None = None,
):
    """最近的模型请求列表（内存环形缓冲，上限由 AISTUDIO_REQUEST_LOG_MAX 决定，默认 1000 条）。"""
    cap = max(100, request_log.max_entries())
    limit = max(1, min(limit, cap))
    return {
        "entries": request_log.list_entries(
            limit=limit, after_id=after_id, cycle=cycle
        ),
        "stats": request_log.stats(),
    }


@app.delete("/api/requests")
async def clear_request_log(_guard: None = Depends(require_web_auth)):
    request_log.clear()
    return {"ok": True}


# ---------------------------------------------------------------- 重放缓存


@app.get("/api/response-cache")
async def get_response_cache(_guard: None = Depends(require_web_auth)):
    """按模型的「最近一次响应」缓存状态。"""
    from aistudio_api.application import response_cache

    return {
        "enabled": response_cache.enabled(),
        "ttl_seconds": response_cache.ttl_seconds(),
        "items": response_cache.snapshot(),
    }


@app.get("/api/response-cache/{model:path}")
async def get_response_cache_item(model: str, _guard: None = Depends(require_web_auth)):
    """取某个模型缓存的**完整正文**（页面弹窗用）。"""
    from aistudio_api.application import response_cache

    item = response_cache.peek(model)
    if item is None:
        return JSONResponse(status_code=404, content={"error": "该模型还没有缓存"})
    return {
        "model": model,
        "text": item.get("text") or "",
        "chars": len(item.get("text") or ""),
        "finish_reason": item.get("finish_reason"),
        "entry_id": item.get("entry_id"),
        "armed": item.get("armed", False),
        "saved_at": item.get("saved_at"),
    }


@app.post("/api/response-cache/{model:path}/arm")
async def arm_response_cache(
    model: str,
    _guard: None = Depends(require_web_auth),
    entry_id: int | None = None,
):
    """把该模型的缓存标记为「下一次请求直接返回」。"""
    from aistudio_api.application import response_cache

    item = response_cache.arm(model, entry_id=entry_id)
    if item is None:
        return JSONResponse(
            status_code=404,
            content={
                "error": "该模型还没有可用缓存，或指定的记录不是最新一条"
            },
        )
    return {"ok": True, "model": model, "chars": len(item.get("text") or "")}


@app.delete("/api/response-cache/{model:path}")
async def disarm_response_cache(model: str, _guard: None = Depends(require_web_auth)):
    from aistudio_api.application import response_cache

    return {"ok": response_cache.disarm(model)}


@app.delete("/api/response-cache")
async def clear_response_cache(
    _guard: None = Depends(require_web_auth), model: str | None = None
):
    from aistudio_api.application import response_cache

    response_cache.clear(model)
    return {"ok": True}


@app.get("/auth/check")
async def auth_check():
    """报告管理接口是否启用鉴权。"""
    return {"auth_enabled": settings.auth_enabled}


def main():
    from aistudio_api.config import settings

    parser = argparse.ArgumentParser(description="AI Studio API Server")
    parser.add_argument("--port", type=int, default=settings.port)
    parser.add_argument(
        "--host",
        default=os.getenv("AISTUDIO_HOST", "127.0.0.1"),
        help="Bind address (default 127.0.0.1 local-only; override with AISTUDIO_HOST)",
    )
    args = parser.parse_args()

    ensure_web_password_initialized(settings)

    loopback_hosts = ("127.0.0.1", "localhost", "::1")
    if not settings.auth_enabled:
        if args.host not in loopback_hosts:
            logger.error(
                "拒绝启动: 绑定非回环地址 %s 但未启用管理密码；"
                "请配置 AISTUDIO_WEB_PASSWORD（或移除 AISTUDIO_ALLOW_NO_AUTH）或将 --host/AISTUDIO_HOST 设为 127.0.0.1",
                args.host,
            )
            sys.exit(1)
        logger.warning(
            "安全提示: 当前以 AISTUDIO_ALLOW_NO_AUTH 免密模式运行，仅监听回环地址 %s",
            args.host,
        )

    import uvicorn

    logger.info(
        "启动服务: 监听端口=%d, 主机=%s, 日志级别=%s",
        args.port,
        args.host,
        get_log_level(),
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level=get_log_level().lower(),
        log_config=None,
        access_log=False,
    )
