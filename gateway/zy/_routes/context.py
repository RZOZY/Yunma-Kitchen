from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response

from .. import routes


@dataclass(frozen=True)
class RouteContext:
    """Callbacks and shared request helpers scoped to a single router."""

    get_http_client: Callable[[], httpx.AsyncClient | None]
    authorize_admin: Callable[[Request], Response | None]
    admin_cookie_ok: Callable[[Request], bool]
    get_admin_csrf: Callable[[Request], str]
    get_upstream_url: Callable[[], str]
    get_upstream_admin_token: Callable[[], str]
    is_https_request: Callable[[Request], bool]
    is_admin_host: Callable[[Request], bool]
    is_admin_entry: Callable[[Request], bool]
    require_stepup: Callable[[Request], Response | None]
    admin_oauth_callback: Callable | None
    get_client_ip: Callable[[Request], str] | None
    get_quick_url: Callable[[], str] | None

    def same_origin_write(self, request: Request) -> bool:
        return routes.same_origin_write(request, self.request_origin(request))

    def require_admin_api(self, request: Request) -> Response | None:
        deny = self.authorize_admin(request)
        if deny is not None:
            return deny
        if "gw_admin" in request.cookies and not self.same_origin_write(request):
            return routes.JSONResponse({"success": False, "message": "拒绝跨源请求"}, status_code=403)
        return None

    def resolve_ip(self, request: Request) -> str:
        if self.get_client_ip is not None:
            return self.get_client_ip(request)
        return (request.client.host if request.client else "") or "unknown"

    def build_gate_info(self, store: Any) -> dict[str, Any]:
        cid = store.get_setting("discord_client_id", "").strip()
        csec = store.get_setting("discord_client_secret", "").strip()
        return {
            **routes.quota_clock(),
            "site_title": store.get_setting("site_title", "雲妈小锅饭"),
            "gate_subtitle": store.get_setting("gate_subtitle", ""),
            "discord_guild_name": store.get_setting("discord_guild_name", "类脑ΟΔΥΣΣΕΙΑ"),
            "discord_guild_invite_url": "",
            "discord_configured": bool(cid and csec),
            "login_url": "/auth/discord/login",
            "activation_cycle_days": store.get_activation_cycle_days(),
            "maintenance_closed": store.is_maintenance_closed(),
            "maintenance_message": store.get_maintenance_message(),
        }

    def gate_401(
        self,
        store: Any,
        *,
        reason: str = "unauthenticated",
        message: str = "请先使用 Discord 验证类脑社区成员身份后进入门户",
        clear_cookie: bool = False,
    ) -> JSONResponse:
        resp = routes.JSONResponse(
            {
                "logged_in": False,
                "error": "authentication_required",
                "reason": reason,
                "message": message,
                "gate": self.build_gate_info(store),
            },
            status_code=401,
        )
        if clear_cookie:
            resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME)
        return resp

    async def require_portal_user(self, request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        store = routes.get_store()
        raw_cookie = request.cookies.get(routes.discord_auth.PORTAL_COOKIE_NAME)
        did, sv = routes.discord_auth.parse_portal_session_full(raw_cookie)
        if not did:
            return None, self.gate_401(store, clear_cookie=bool(raw_cookie))
        if not self.same_origin_write(request):
            return None, routes.JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)
        user = store.get_discord_user(did)
        if store.peer.enabled and (not user or (sv is not None and sv > int(user.get("session_ver", 1)))):
            await store.peer.pull(quick=True)
            user = store.get_discord_user(did)
        if not user:
            return None, self.gate_401(store, reason=store.signout_reason(did), clear_cookie=True)
        if sv is not None and int(user.get("session_ver", 1)) != int(sv):
            return None, self.gate_401(
                store,
                reason="unauthenticated",
                message="你的门户登录态已更新或已失效，请重新使用 Discord 登录。",
                clear_cookie=True,
            )
        user["is_admin"] = store.is_admin_discord(did)
        if user["is_banned"]:
            info = store.ban_info(user)
            if routes.time.time() >= info["ban_expires_at"] and not info["active_appeal"]:
                store.tick_lottery_and_audits()
                return None, self.gate_401(store, reason="account_banned", clear_cookie=True)
            if (request.method, request.url.path) not in {
                ("GET", "/api/portal/me"), ("POST", "/api/portal/appeals"),
                ("GET", "/auth/discord/logout"), ("POST", "/auth/discord/logout"),
            }:
                return None, routes.JSONResponse({"ok": False, "error": "account_banned"}, status_code=403)
            user["ban_info"] = info
            return user, None
        if user["is_admin"]:
            return user, None
        if user["guild_status"] != "active" or routes.time.time() >= user["activated_until"]:
            reason = "guild_revoked" if user["guild_status"] != "active" else "lease_expired"
            store.kick_delete(did, reason=reason, session_ver=user["session_ver"])
            return None, self.gate_401(store, reason=reason, clear_cookie=True,
                                       message="社区资格或七天租约已失效，请重新登录 Discord。")
        if store.is_maintenance_closed():
            return None, routes.JSONResponse({"ok": False, "error": "site_maintenance",
                                               "message": store.get_maintenance_message()}, status_code=503)
        client = self.get_http_client()
        if client is not None:
            rev = await routes.discord_auth.reverify_discord_user(client=client, store=store, discord_id=did)
            if rev.user and rev.active:
                user = dict(rev.user, is_admin=False)
            if not rev.active and not rev.transient_error:
                reason = "lease_expired" if rev.reason_code == "lease_expired" else "guild_revoked"
                return None, self.gate_401(store, reason=reason, clear_cookie=True, message=rev.message)
        return user, None

    def request_origin(self, request: Request) -> str:
        host = (request.headers.get("host") or request.url.netloc or "127.0.0.1:3001").strip()
        bare_host = host.split(":", 1)[0].lower()
        is_tls = self.is_https_request(request) or bare_host.endswith(".trycloudflare.com")
        proto = "https" if is_tls else (request.url.scheme or "http")
        return f"{proto}://{host}".rstrip("/")

    def public_origin(self, request: Request) -> str:
        store = routes.get_store()
        configured = store.get_setting("public_base_url", "").strip().rstrip("/")
        if configured:
            return configured
        if self.get_quick_url is not None:
            q_url = (self.get_quick_url() or "").strip().rstrip("/")
            if q_url:
                return q_url
        return self.request_origin(request)

    def redirect_uri(self, request: Request) -> str:
        store = routes.get_store()
        cfg = store.get_setting("discord_redirect_uri", "").strip()
        if cfg:
            loopback = {"127.0.0.1", "localhost"}
            if (not self.is_https_request(request) and request.url.scheme == "http"
                    and not (request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"))
                    and request.url.hostname in loopback and request.url.username is None
                    and routes.urlsplit(cfg).hostname not in loopback | {"::1"}):
                return f"{self.request_origin(request)}/auth/discord/callback"
            return cfg
        # Always match the browser's current visiting origin so local 127.0.0.1 and public tunnel cookies never cross-wire
        return f"{self.request_origin(request)}/auth/discord/callback"

    def recommended_redirect_uris(self, request: Request) -> list[str]:
        uris: list[str] = []
        for candidate in (
            f"{self.request_origin(request)}/auth/discord/callback",
            "http://127.0.0.1:3001/auth/discord/callback",
            "http://localhost:3001/auth/discord/callback",
            f"{(self.get_quick_url() or '').strip().rstrip('/')}/auth/discord/callback"
            if self.get_quick_url is not None and (self.get_quick_url() or "").strip()
            else "",
            f"{routes.get_store().get_setting('public_base_url', '').strip().rstrip('/')}/auth/discord/callback"
            if routes.get_store().get_setting("public_base_url", "").strip()
            else "",
        ):
            if candidate and candidate not in uris:
                uris.append(candidate)
        return uris

    async def fetch_upstream_matrix(self) -> dict[str, Any] | None:
        client = self.get_http_client()
        if client is None:
            return None
        hdrs: dict[str, str] = {"X-Relay-Source": "yunma-kitchen"}
        tok = self.get_upstream_admin_token()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        try:
            r = await client.get(
                f"{self.get_upstream_url().rstrip('/')}/rotation/matrix",
                headers=hdrs,
                timeout=3.5,
            )
            if r.status_code == 200:
                mat = r.json()
                if isinstance(mat, dict) and isinstance(mat.get("pool_totals"), dict):
                    routes.get_store().sync_upstream_pool_totals(mat["pool_totals"])
                return mat
        except Exception:
            pass
        return None
