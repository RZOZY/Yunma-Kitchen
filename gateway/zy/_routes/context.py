from __future__ import annotations

import asyncio
import os
import time
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response

from .. import routes
from .._db.capacity import with_account_tiers
from .._db.schema import DEFAULT_GATE_FOOT_HINT, DEFAULT_GATE_LOGIN_BTN_TEXT
from .._db.standing import PreBlacklistError


@dataclass
class TierReferenceCache:
    matrix: dict[str, Any] = field(default_factory=dict)
    live_ids: frozenset[str] = frozenset()
    refresh_after: float = 0.0
    task: asyncio.Task[None] | None = None
    api_key: str = ""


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

    _tier_cache: dict[tuple[str, str], TierReferenceCache] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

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

    @staticmethod
    def site_info(store: Any, *, preview: bool = True) -> dict[str, Any]:
        announcements = store.get_announcements(enabled_only=True)
        legacy = store.get_setting("site_announcement", "")
        tagline = store.get_setting("site_tagline", "")
        return {
            "site_title": store.get_setting("site_title", "雲猫小锅饭"),
            "site_tagline": tagline,
            "site_announcement": legacy,
            "announcements": announcements,
            "active_announcement": store.pick_active_announcement(enabled_items=announcements),
            "maintenance_closed": store.is_maintenance_closed(),
            "maintenance_message": store.get_maintenance_message(),
        }

    def build_gate_info(self, store: Any, *, preview: bool = True) -> dict[str, Any]:
        cid = store.get_setting("discord_client_id", "").strip()
        csec = store.get_setting("discord_client_secret", "").strip()
        guild = store.get_setting("discord_guild_name", "类脑ΟΔΥΣΣΕΙΑ")
        days = store.get_activation_cycle_days()
        rules = [
            {**rule, "text": rule["text"].replace("{cycle_days}", str(days)).replace("{guild_name}", guild)}
            for rule in store.get_gate_rules() if rule["enabled"]
        ]
        return {
            **routes.quota_clock(),
            **self.site_info(store, preview=preview),
            "gate_subtitle": store.get_setting("gate_subtitle", ""),
            "gate_rules": rules,
            "gate_login_btn_text": store.get_setting("gate_login_btn_text", DEFAULT_GATE_LOGIN_BTN_TEXT),
            "gate_foot_hint": store.get_setting("gate_foot_hint", DEFAULT_GATE_FOOT_HINT),
            "discord_guild_name": guild,
            "discord_guild_invite_url": "",
            "discord_configured": bool(cid and csec),
            "login_url": "/auth/discord/login",
            "activation_cycle_days": days,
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
                "gate": self.build_gate_info(store, preview=False),
            },
            status_code=401,
        )
        if clear_cookie:
            resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME, path="/")
        return resp

    def pre_blacklist_gate(self, store):
        return self.gate_401(store, reason=PreBlacklistError.reason_code,
                             message=PreBlacklistError.message, clear_cookie=True)

    async def require_portal_user(self, request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        store = routes.get_store()
        raw_cookie = request.cookies.get(routes.discord_auth.PORTAL_COOKIE_NAME)
        did, sv = routes.discord_auth.parse_portal_session_full(raw_cookie)
        if not did:
            return None, self.gate_401(store, clear_cookie=bool(raw_cookie))
        if not self.same_origin_write(request):
            return None, routes.JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)
        user = store.get_discord_user(did)
        read_only = request.method in {"GET", "HEAD"}
        if read_only:
            with closing(store._connect()) as conn:
                blocked = store.is_pre_blacklisted_locked(conn, did)
        else:
            blocked = store.check_and_lock_pre_blacklist(did, (user or {}).get("username", ""))
        if blocked:
            return None, self.pre_blacklist_gate(store)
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
                return None, self.gate_401(store, reason="account_banned", clear_cookie=True)
            if (request.method, request.url.path) not in {
                ("GET", "/api/portal/me"), ("POST", "/api/portal/appeals"),
                ("POST", "/auth/discord/logout"),
            }:
                return None, routes.JSONResponse({"ok": False, "error": "account_banned"}, status_code=403)
            user["ban_info"] = info
            return user, None
        if user["is_admin"]:
            return user, None
        if user["guild_status"] != "active":
            if not read_only:
                store.kick_delete(did, reason="guild_revoked", session_ver=user["session_ver"])
            return None, self.gate_401(store, reason="guild_revoked", clear_cookie=True,
                                       message="社区资格已失效，请重新登录 Discord。")
        if routes.time.time() >= user["activated_until"]:
            return None, self.gate_401(store, reason="lease_expired", clear_cookie=True,
                                       message="七天租约已到期，请重新登录 Discord 续期。")
        if store.is_maintenance_closed():
            return None, routes.JSONResponse({"ok": False, "error": "site_maintenance",
                                               "message": store.get_maintenance_message()}, status_code=503)
        client = self.get_http_client()
        if client is not None and not read_only:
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

    def _tier_entry(self, store, base: str) -> TierReferenceCache:
        key = (str(store.db_path), base)
        return self._tier_cache.setdefault(key, TierReferenceCache())

    def upstream_headers(self) -> dict[str, str]:
        return self._relay_headers(self.get_upstream_admin_token())

    def inference_headers(self, api_key: str = "") -> dict[str, str]:
        token = (os.getenv("GATEWAY_UPSTREAM_API_KEY", "").strip() or api_key.strip()
                 or os.getenv("UPSTREAM_API_KEY", "").strip() or self.get_upstream_admin_token())
        return self._relay_headers(token)

    @staticmethod
    def _relay_headers(token: str) -> dict[str, str]:
        headers = {"X-Relay-Source": "yunma-kitchen"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def fetch_signer_status(self) -> dict[str, str]:
        unavailable = {"status": "unknown", "detail": "WAA Signer diagnostics unavailable"}
        client = self.get_http_client()
        if client is None:
            return unavailable
        try:
            response = await client.get(f"{self.get_upstream_url().rstrip('/')}/stats",
                                        headers=self.upstream_headers(), timeout=2.5)
            if response.status_code != 200:
                return unavailable
            stats = response.json()
            signer = stats.get("waa_signer") if isinstance(stats, dict) else None
            if not isinstance(signer, dict) or signer.get("status") not in (
                "mock_disabled", "binary_missing", "daemon_down", "ipc_healthy"
            ):
                return unavailable
            detail = signer.get("detail")
            return {"status": signer["status"], "detail": detail if isinstance(detail, str) else ""}
        except (httpx.HTTPError, TimeoutError, OSError, ValueError, RecursionError):
            return unavailable

    async def _fetch_matrix(self, client, base: str, timeout: float) -> dict[str, Any] | None:
        try:
            sampled_at = time.time()
            response = await client.get(
                f"{base}/rotation/matrix", headers=self.upstream_headers(), timeout=timeout
            )
            if response.status_code == 200:
                matrix = response.json()
                if isinstance(matrix, dict) and isinstance(matrix.get("accounts", []), list):
                    if isinstance(matrix.get("pool_totals"), dict):
                        totals = with_account_tiers(matrix["pool_totals"], matrix.get("accounts"))
                        matrix["pool_totals"] = totals
                    matrix.setdefault("sampled_at", sampled_at)
                    return matrix
        except Exception:
            pass
        return None

    async def fetch_upstream_matrix(self, *, sync_caps=False) -> dict[str, Any] | None:
        client = self.get_http_client()
        if client is None:
            return None
        if sync_caps:
            return await routes.get_store().refresh_upstream_matrix(sync_caps=True)
        return await self._fetch_matrix(client, self.get_upstream_url().rstrip("/"), 3.5)

    @staticmethod
    def matrix_age(matrix):
        from ..time_utils import pt_date_key

        now = time.time()
        sampled = (matrix or {}).get("sampled_at")
        if type(sampled) not in (float, int) or not 0 < sampled < float("inf"):
            return dict(sampled_at=None, snapshot_age_sec=None, snapshot_fresh=False)
        age = now - sampled
        return dict(sampled_at=sampled, snapshot_age_sec=age,
                    snapshot_fresh=0 <= age <= 300 and matrix.get("pt_date") == pt_date_key(now))

    async def _refresh_tiers(self, client, base: str, entry: TierReferenceCache) -> None:
        async def fetch_models() -> None:
            response = await client.get(
                f"{base}/v1beta/models", headers=self.inference_headers(entry.api_key), timeout=2.5
            )
            if response.status_code == 200:
                models = response.json().get("models")
                if isinstance(models, list):
                    entry.live_ids = frozenset(
                        routes.normalize_base_model(name)
                        for item in models if isinstance(item, dict)
                        if (name := str(item.get("name") or "").removeprefix("models/"))
                        and not name.startswith(("抗截断-", "流式扛截断-"))
                    )

        try:
            # Bound the whole refresh, even for transports without HTTP timeout support.
            matrix, _ = await asyncio.wait_for(asyncio.gather(
                self._fetch_matrix(client, base, 2.5), fetch_models(), return_exceptions=True
            ), timeout=2.5)
            if isinstance(matrix, dict):
                entry.matrix = matrix
        except (TimeoutError, asyncio.CancelledError):
            pass
        finally:
            entry.refresh_after = time.monotonic() + 45.0
            entry.task = None

    async def tier_reference(self, store, *, refresh: bool, api_key: str = "") -> TierReferenceCache:
        base = self.get_upstream_url().rstrip("/")
        entry = self._tier_entry(store, base)
        client = self.get_http_client()
        if client is not None and (refresh or time.monotonic() >= entry.refresh_after):
            # No await before publishing the task. All callers on this loop share one refresh.
            if entry.task is None or entry.task.done():
                entry.api_key = api_key
                entry.task = asyncio.create_task(self._refresh_tiers(client, base, entry))
            if refresh:
                await asyncio.shield(entry.task)
        return entry
