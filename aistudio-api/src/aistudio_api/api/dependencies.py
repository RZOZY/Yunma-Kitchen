"""Shared FastAPI dependencies."""

from __future__ import annotations

import hmac
import os
import secrets
import time

from fastapi import HTTPException, Request

from aistudio_api.config import settings
from aistudio_api.infrastructure.gateway.client import AIStudioClient
from aistudio_api.infrastructure.utils.logger import get_logger

from .state import runtime_state

logger = get_logger("auth")


def _extract_request_token(request: Request) -> str | None:
    # 1. Google Gemini standard query param: ?key=...
    query_key = request.query_params.get("key")
    if query_key and query_key.strip():
        return query_key.strip()

    # 2. Google Gemini standard header: x-goog-api-key
    goog_key = (request.headers.get("x-goog-api-key") or "").strip()
    if goog_key:
        return goog_key

    # 3. Standard x-api-key header
    api_key = (request.headers.get("x-api-key") or "").strip()
    if api_key:
        return api_key

    # 4. Bearer token in Authorization header
    authorization = (request.headers.get("authorization") or "").strip()
    if not authorization:
        return None

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None

    token = token.strip()
    return token or None


def _raw_regular_api_keys() -> set[str]:
    from aistudio_api.infrastructure.gateway.model_defaults import get_configured_api_keys

    return get_configured_api_keys() | settings.api_keys


def _verified_relay(request: Request, password: str) -> bool:
    secret = os.getenv("EGG_INTERNAL_RELAY_SECRET", "").strip() or password
    headers = request.headers
    if not secret or any(
        len(headers.getlist(key)) > 1
        for key in ("x-egg-relay-ts", "x-egg-relay-sig", "x-egg-is-admin",
                    "x-egg-discord-id", "x-relay-source")
    ):
        return False
    ts = headers.get("x-egg-relay-ts", "")
    bit = headers.get("x-egg-is-admin")
    sig = headers.get("x-egg-relay-sig", "")
    if (bit not in ("0", "1") or not sig.isascii() or not ts.isascii()
            or not ts.isdecimal() or len(ts) > 12 or abs(int(time.time()) - int(ts)) > 60):
        return False
    discord_id = headers.get("x-egg-discord-id", "")
    payload = f"{ts}\n{bit}\n{discord_id}\n{request.method.upper()}\n{request.url.path}"
    expected = hmac.digest(secret.encode(), payload.encode(), "sha256").hex()
    return hmac.compare_digest(sig, expected)


def trusted_caller(request: Request) -> tuple[bool, str]:
    """Never fall back to direct password auth on a marked relay request."""
    raw_regular_api_keys = _raw_regular_api_keys()
    password = settings.web_password or ""
    if not password.strip() or password in raw_regular_api_keys:
        password = ""
    if any(k.lower() == "x-relay-source" or k.lower().startswith("x-egg-")
           for k in request.headers):
        if not _verified_relay(request, password):
            return False, ""
        return (request.headers.get("x-egg-is-admin") == "1",
                request.headers.get("x-egg-discord-id", "").strip())
    token = _extract_request_token(request)
    return bool(password and token and secrets.compare_digest(
        token.encode(), password.encode()
    )), ""


def is_trusted_admin_request(request: Request) -> bool:
    return trusted_caller(request)[0]


def require_web_auth(request: Request) -> None:
    """保护管理控制台路由 (通过环境变量 AISTUDIO_WEB_PASSWORD 配置密码)。"""
    if not settings.auth_enabled:
        return

    token = _extract_request_token(request)
    if (
        token
        and settings.web_password
        and settings.web_password.strip()
        and secrets.compare_digest(token, settings.web_password)
    ):
        return
    client_ip = request.client.host if request.client else "unknown"
    logger.warning("管理控制台鉴权失败: 客户端=%s", client_ip)
    raise HTTPException(
        status_code=401,
        detail="管理控制台鉴权失败，请输入正确的管理密码",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_api_key(request: Request) -> None:
    """保护对外 Gemini API 路由 (通过 config.yaml 中的 api_keys 配置)。"""
    all_valid_keys = _raw_regular_api_keys()
    _has_password = bool((settings.web_password or "").strip())

    # 只有「既没有 api_keys 也没有管理密码」时才免密开放。
    # 之前只判断 all_valid_keys，导致设了 AISTUDIO_WEB_PASSWORD 但 api_keys 为空时
    # 整个 /v1 路由完全不校验——服务绑 0.0.0.0 时局域网任何人都能白嫖配额。
    if not all_valid_keys and not _has_password:
        return

    token = _extract_request_token(request)
    if not token:
        client_ip = request.client.host if request.client else "unknown"
        logger.warning("API 鉴权失败: 客户端=%s, 缺少 API Key", client_ip)
        raise HTTPException(
            status_code=401,
            detail={
                "message": "Invalid or missing API key. Pass via 'x-goog-api-key' header, 'key' query parameter, or 'Authorization: Bearer <key>'",
                "type": "authentication_error",
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    if token in all_valid_keys:
        return

    # 匹配管理密码（管理员具备超级 API 访问权限）
    if (
        token
        and settings.web_password
        and settings.web_password.strip()
        and secrets.compare_digest(token, settings.web_password)
    ):
        return
    client_ip = request.client.host if request.client else "unknown"
    logger.warning("API 鉴权失败: 客户端=%s, API Key 无效", client_ip)
    raise HTTPException(
        status_code=401,
        detail={
            "message": "Invalid API key provided",
            "type": "authentication_error",
        },
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_client() -> AIStudioClient:
    if runtime_state.client is None:
        logger.error("客户端未初始化，无法处理请求")
        raise HTTPException(
            503,
            detail={"message": "Client not initialized", "type": "service_unavailable"},
        )
    return runtime_state.client


def get_account_service():
    if runtime_state.account_service is None:
        logger.error("账号服务未初始化，无法处理请求")
        raise HTTPException(
            503,
            detail={
                "message": "Account service not initialized",
                "type": "service_unavailable",
            },
        )
    return runtime_state.account_service


def get_runtime_state():
    return runtime_state
