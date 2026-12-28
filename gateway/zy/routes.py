"""FastAPI router wiring Yunma-Kitchen Community Portal, Discord OAuth2, and Admin APIs."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, File, Request, UploadFile, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import backup_mgr, discord_auth, mihomo_mgr, vps_monitor
from .admin_zy_ui import ADMIN_ZY_HTML
from .buckets import normalize_base_model, resolve_bucket
from .csp import csp_html_response
from .db import UNLIMITED, get_store
from .portal_ui import PORTAL_HTML
from .legal_pages import PRIVACY_HTML, TERMS_HTML
from .request_origin import same_origin_write
from .peer_sync import register_peer_routes
from .time_utils import quota_clock
from ._routes import admin_accounts as _admin_accounts, admin_core as _admin_core
from ._routes import admin_mihomo as _admin_mihomo, portal as _portal
from ._routes.context import RouteContext as _RouteContext


def build_zy_router(
    *,
    get_http_client: Callable[[], httpx.AsyncClient | None],
    require_admin_api: Callable[[Request], Response | None],
    admin_cookie_ok: Callable[[Request], bool],
    get_admin_csrf: Callable[[Request], str],
    get_upstream_url: Callable[[], str],
    get_upstream_admin_token: Callable[[], str],
    is_https_request: Callable[[Request], bool],
    is_admin_host: Callable[[Request], bool] = lambda request: False,
    is_admin_entry: Callable[[Request], bool] = lambda request: True,
    require_stepup: Callable[[Request], Response | None] = lambda request: None,
    admin_oauth_callback: Callable | None = None,
    get_client_ip: Callable[[Request], str] | None = None,
    get_quick_url: Callable[[], str] | None = None,
) -> APIRouter:
    router = APIRouter()
    register_peer_routes(router, get_store)
    from .identity import BrowserRoute
    router.route_class = BrowserRoute

    deps = _RouteContext(
        get_http_client=get_http_client,
        authorize_admin=require_admin_api,
        admin_cookie_ok=admin_cookie_ok,
        get_admin_csrf=get_admin_csrf,
        get_upstream_url=get_upstream_url,
        get_upstream_admin_token=get_upstream_admin_token,
        is_https_request=is_https_request,
        is_admin_host=is_admin_host,
        is_admin_entry=is_admin_entry,
        require_stepup=require_stepup,
        admin_oauth_callback=admin_oauth_callback,
        get_client_ip=get_client_ip,
        get_quick_url=get_quick_url,
    )
    get_store().set_matrix_refresher(deps.fetch_upstream_matrix)
    _portal.register_routes(router, deps)
    _admin_core.register_routes(router, deps)
    _admin_mihomo.register_routes(router, deps)
    _admin_accounts.register_routes(router, deps)
    return router
