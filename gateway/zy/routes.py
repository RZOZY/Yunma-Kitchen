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
from .db import UNLIMITED, get_store
from .portal_ui import PORTAL_HTML
from .legal_pages import PRIVACY_HTML, TERMS_HTML
from .request_origin import same_origin_write
from .peer_sync import register_peer_routes
from .time_utils import quota_clock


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

    def _same_origin_write(request: Request) -> bool:
        return same_origin_write(request, _request_origin(request))

    authorize_admin = require_admin_api

    def _require_admin_write(request: Request) -> Response | None:
        deny = authorize_admin(request)
        if deny is not None:
            return deny
        if "gw_admin" in request.cookies and not _same_origin_write(request):
            return JSONResponse({"success": False, "message": "拒绝跨源请求"}, status_code=403)
        return None

    require_admin_api = _require_admin_write

    def _resolve_ip(request: Request) -> str:
        if get_client_ip is not None:
            return get_client_ip(request)
        return (request.client.host if request.client else "") or "unknown"

    def _build_gate_info(store: Any) -> dict[str, Any]:
        cid = store.get_setting("discord_client_id", "").strip()
        csec = store.get_setting("discord_client_secret", "").strip()
        return {
            **quota_clock(),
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

    def _gate_401(
        store: Any,
        *,
        reason: str = "unauthenticated",
        message: str = "请先使用 Discord 验证类脑社区成员身份后进入门户",
        clear_cookie: bool = False,
    ) -> JSONResponse:
        resp = JSONResponse(
            {
                "logged_in": False,
                "error": "authentication_required",
                "reason": reason,
                "message": message,
                "gate": _build_gate_info(store),
            },
            status_code=401,
        )
        if clear_cookie:
            resp.delete_cookie(discord_auth.PORTAL_COOKIE_NAME)
        return resp

    async def _require_portal_user(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        store = get_store()
        raw_cookie = request.cookies.get(discord_auth.PORTAL_COOKIE_NAME)
        did, sv = discord_auth.parse_portal_session_full(raw_cookie)
        if not did:
            return None, _gate_401(store, clear_cookie=bool(raw_cookie))
        if not _same_origin_write(request):
            return None, JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)
        user = store.get_discord_user(did)
        if store.peer.enabled and (not user or (sv is not None and sv > int(user.get("session_ver", 1)))):
            await store.peer.pull(quick=True)
            user = store.get_discord_user(did)
        if not user:
            return None, _gate_401(store, clear_cookie=True)
        if sv is not None and int(user.get("session_ver", 1)) != int(sv):
            return None, _gate_401(
                store,
                reason="unauthenticated",
                message="你的门户登录态已更新或已失效，请重新使用 Discord 登录。",
                clear_cookie=True,
            )
        if user.get("is_banned"):
            reason_txt = f"（{user['ban_reason']}）" if user.get("ban_reason") else ""
            return None, _gate_401(
                store,
                reason="account_banned",
                message=f"你的社区账号已被管理员限制使用公益站{reason_txt}。",
                clear_cookie=True,
            )
        if user.get("guild_status") != "active":
            reason_txt = f"（{user['revoke_reason']}）" if user.get("revoke_reason") else ""
            return None, _gate_401(
                store,
                reason="guild_revoked",
                message=f"你的社区成员或验证身份组状态已失效{reason_txt}，请重新使用 Discord 登录核验。",
                clear_cookie=True,
            )
        discord_auth.maybe_schedule_background_reverify(
            client=get_http_client(),
            store=store,
            discord_id=did,
        )
        return user, None

    def _request_origin(request: Request) -> str:
        host = (request.headers.get("host") or request.url.netloc or "127.0.0.1:3001").strip()
        bare_host = host.split(":", 1)[0].lower()
        is_tls = is_https_request(request) or bare_host.endswith(".trycloudflare.com")
        proto = "https" if is_tls else (request.url.scheme or "http")
        return f"{proto}://{host}".rstrip("/")

    def _public_origin(request: Request) -> str:
        store = get_store()
        configured = store.get_setting("public_base_url", "").strip().rstrip("/")
        if configured:
            return configured
        if get_quick_url is not None:
            q_url = (get_quick_url() or "").strip().rstrip("/")
            if q_url:
                return q_url
        return _request_origin(request)

    def _redirect_uri(request: Request) -> str:
        store = get_store()
        cfg = store.get_setting("discord_redirect_uri", "").strip()
        if cfg:
            loopback = {"127.0.0.1", "localhost"}
            if (not is_https_request(request) and request.url.scheme == "http"
                    and not (request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"))
                    and request.url.hostname in loopback and request.url.username is None
                    and urlsplit(cfg).hostname not in loopback | {"::1"}):
                return f"{_request_origin(request)}/auth/discord/callback"
            return cfg
        # Always match the browser's current visiting origin so local 127.0.0.1 and public tunnel cookies never cross-wire
        return f"{_request_origin(request)}/auth/discord/callback"

    def _recommended_redirect_uris(request: Request) -> list[str]:
        uris: list[str] = []
        for candidate in (
            f"{_request_origin(request)}/auth/discord/callback",
            "http://127.0.0.1:3001/auth/discord/callback",
            "http://localhost:3001/auth/discord/callback",
            f"{(get_quick_url() or '').strip().rstrip('/')}/auth/discord/callback"
            if get_quick_url is not None and (get_quick_url() or "").strip()
            else "",
            f"{get_store().get_setting('public_base_url', '').strip().rstrip('/')}/auth/discord/callback"
            if get_store().get_setting("public_base_url", "").strip()
            else "",
        ):
            if candidate and candidate not in uris:
                uris.append(candidate)
        return uris

    async def _fetch_upstream_matrix() -> dict[str, Any] | None:
        client = get_http_client()
        if client is None:
            return None
        hdrs: dict[str, str] = {"X-Relay-Source": "yunma-kitchen"}
        tok = get_upstream_admin_token()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        try:
            r = await client.get(
                f"{get_upstream_url().rstrip('/')}/rotation/matrix",
                headers=hdrs,
                timeout=3.5,
            )
            if r.status_code == 200:
                mat = r.json()
                if isinstance(mat, dict) and isinstance(mat.get("pool_totals"), dict):
                    get_store().sync_upstream_pool_totals(mat["pool_totals"])
                return mat
        except Exception:
            pass
        return None

    # ==================================================================
    # 1. Public Community Charity Portal & Discord OAuth2
    # ==================================================================

    @router.get("/terms", response_class=HTMLResponse)
    async def terms_page() -> HTMLResponse:
        return HTMLResponse(TERMS_HTML)

    @router.get("/privacy", response_class=HTMLResponse)
    async def privacy_page() -> HTMLResponse:
        return HTMLResponse(PRIVACY_HTML)

    def _ensure_portal_oauth_ctx(request: Request, resp: Response) -> str:
        ctx = (request.cookies.get("zy_oauth_ctx") or "").strip()
        if not (16 <= len(ctx) <= 128 and ctx.isascii()):
            ctx = secrets.token_urlsafe(24)
            resp.set_cookie(
                "zy_oauth_ctx", ctx, max_age=86400 * 30, httponly=True,
                path="/", secure=is_https_request(request), samesite="lax",
            )
        return ctx

    @router.get("/", response_class=HTMLResponse)
    @router.get("/portal", response_class=HTMLResponse)
    async def portal_home(request: Request) -> Response:
        if request.url.path == "/" and is_admin_host(request):
            return RedirectResponse("/admin" if admin_cookie_ok(request) else "/login", 302)
        resp = HTMLResponse(PORTAL_HTML)
        _ensure_portal_oauth_ctx(request, resp)
        return resp

    @router.get("/api/portal/gate")
    async def portal_gate_info(request: Request) -> Response:
        store = get_store()
        resp = JSONResponse({"ok": True, **_build_gate_info(store)})
        _ensure_portal_oauth_ctx(request, resp)
        return resp

    @router.get("/api/portal/status")
    async def portal_status(request: Request) -> Any:
        _user, deny = await _require_portal_user(request)
        if deny is not None:
            return deny
        store = get_store()
        buckets = store.list_buckets()
        matrix = await _fetch_upstream_matrix()
        pool_totals = (matrix or {}).get("pool_totals") or {}

        out_buckets = []
        for b in buckets:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            b_norm = normalize_base_model(bid)
            # 1:1 exact upstream quota entry matching (never lumping distinct Flash/Lite models)
            lim_sum = 0
            rem_sum = 0
            avail_accs = 0
            for m_name, pt in pool_totals.items():
                m_norm = normalize_base_model(str(m_name))
                if m_norm == b_norm or resolve_bucket(str(m_name), buckets) == bid:
                    lim_sum += int(pt.get("limit") or 0)
                    rem_sum += int(pt.get("remaining") or 0)
                    avail_accs = max(avail_accs, int(pt.get("available_accounts") or 0))
            if matrix is None:
                health = "ok"
                rem_pct = None
            elif avail_accs <= 0:
                health = "down"
                rem_pct = 0
            else:
                rem_pct = round((rem_sum / max(1, lim_sum)) * 100.0, 1) if lim_sum > 0 else 100.0
                health = "ok" if rem_pct >= 20 else "busy"

            out_buckets.append(
                {
                    "id": bid,
                    "display_name": b["display_name"],
                    "default_daily_limit": b["default_daily_limit"],
                    "health": health,
                    "pool_remaining_pct": rem_pct,
                }
            )

        return {
            **quota_clock(),
            "site_title": store.get_setting("site_title", "雲妈小锅饭"),
            "site_announcement": store.get_setting("site_announcement", ""),
            "maintenance_closed": store.is_maintenance_closed(),
            "maintenance_message": store.get_maintenance_message(),
            "discord_guild_name": store.get_setting("discord_guild_name", "类脑ΟΔΥΣΣΕΙΑ"),
            "discord_guild_invite_url": "",
            "public_base_url": _public_origin(request),
            "buckets": out_buckets,
        }

    @router.get("/api/portal/me")
    async def portal_me(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = get_store()
        did = user["discord_id"]
        keys = [k for k in store.list_keys() if k.get("owner_type") == "discord" and k.get("discord_id") == did]
        if not keys:
            user, key_row = store.issue_or_get_discord_key(
                discord_id=did,
                username=user["username"],
                global_name=user["global_name"],
                avatar=user["avatar"],
                guild_id=user["guild_id"],
                activate_lease=False,
            )
        else:
            key_row = keys[0]
        tier = store.get_tier(user["tier_id"])
        if not store.has_complete_upstream_caps():
            await _fetch_upstream_matrix()
        return {
            "logged_in": True,
            "user": {
                "discord_id": user["discord_id"],
                "username": user["username"],
                "global_name": user["global_name"],
                "avatar": user["avatar"],
                "avatar_url": discord_auth.build_discord_avatar_url(user["discord_id"], user["avatar"]),
                "guild_id": user["guild_id"],
                "guild_verified_at": user["guild_verified_at"],
                "guild_status": user["guild_status"],
                "roles": user["roles"],
                "tier_id": user["tier_id"],
                "tier_name": tier.get("name", user["tier_id"]),
                "is_banned": user["is_banned"],
                "penalty_stacks": user.get("penalty_stacks", 0),
                "application_frozen": user.get("application_frozen", False),
                "freeze_reason": user.get("freeze_reason", ""),
                "daily_loss_streak": user.get("daily_loss_streak", 0),
            },
            "activation": store.build_activation_snapshot(user),
            "key": {
                "key_value": key_row["key_value"],
                "key_preview": key_row["key_preview"],
                "enabled": key_row["enabled"],
                "save_payload": key_row["save_payload"],
            },
            "quota": store.get_quota_snapshot_for_key(key_row),
            "lottery": store.get_portal_lottery_state(did),
        }

    @router.get("/api/portal/records")
    async def portal_records(request: Request, limit: int = 80) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        q = request.query_params
        try:
            data = await asyncio.to_thread(
                get_store().get_portal_user_records, user["discord_id"],
                range_mode=q.get("range", "current_cycle"), status_filter=q.get("status", "all"),
                protocol=q.get("protocol", ""), model=q.get("model", ""), search=q.get("q", ""), limit=limit,
            )
            return JSONResponse(data, headers={"Cache-Control": "private, no-store"})
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/api/portal/lottery")
    async def portal_get_lottery(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        # Opportunistically refresh upstream pool totals if uninitialized or missing migrated pg-* keys
        store = get_store()
        if not store.has_complete_upstream_caps():
            await _fetch_upstream_matrix()
        return store.get_portal_lottery_state(user["discord_id"])

    @router.get("/api/portal/lottery/arena")
    async def portal_lottery_arena(request: Request, sim_bucket: str = "", sim_quota: int = 0):
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        data = await asyncio.to_thread(get_store().get_lottery_arena, user["discord_id"],
                                       sim_bucket=sim_bucket.strip(), sim_quota=sim_quota)
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @router.get("/api/portal/lottery/arena/avatar/{avatar}")
    async def portal_arena_avatar(request: Request, avatar: str):
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        client = get_http_client()
        if client is None or not re.fullmatch(r"(?:a_)?[0-9a-f]{32}", avatar):
            return Response(status_code=404)
        url = get_store().arena_avatar_url(avatar)
        if url:
            try:
                image = await client.get(url, timeout=4, follow_redirects=False)
                mime = image.headers.get("content-type", "").split(";")[0]
                if image.status_code == 200 and mime in {"image/png", "image/webp", "image/gif", "image/jpeg"}:
                    return Response(image.content, media_type=mime, headers={
                        "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})
            except httpx.HTTPError:
                pass
        return Response(status_code=404)

    @router.post("/api/portal/lottery/apply")
    async def portal_lottery_apply(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        body = await request.json()
        bucket_id = str((body or {}).get("bucket_id") or "").strip()
        try:
            req_q = int((body or {}).get("requested_quota") or 0)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "message": "申请份额必须是有效整数"}, status_code=400)
        store = get_store()
        if store.is_maintenance_closed():
            return JSONResponse({"ok": False, "error": "site_maintenance", "message": store.get_maintenance_message()}, status_code=503)
        try:
            res = store.submit_or_update_lottery_application(user["discord_id"], bucket_id, req_q)
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/lottery/cancel")
    async def portal_lottery_cancel(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = get_store()
        try:
            res = store.cancel_lottery_application(user["discord_id"])
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/lottery/release")
    async def portal_lottery_release(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = get_store()
        try:
            res = store.release_active_grant(user["discord_id"])
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/appeals")
    async def portal_submit_appeal(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        body = await request.json()
        reason = str((body or {}).get("reason") or "").strip()
        store = get_store()
        try:
            res = store.submit_penalty_appeal(user["discord_id"], reason)
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/activate")
    async def portal_activate_lease(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = get_store()
        did = user["discord_id"]
        client = get_http_client()
        if client is not None:
            rev = await discord_auth.reverify_discord_user(
                client=client,
                store=store,
                discord_id=did,
                force=True,
            )
            if not rev.active and not rev.transient_error and rev.reason_code != "no_oauth_token":
                resp = JSONResponse(
                    {
                        "ok": False,
                        "error": "guild_revoked",
                        "reason": rev.reason_code or "guild_revoked",
                        "message": rev.message or "社区成员或身份组核验未通过，无法续期。",
                    },
                    status_code=403,
                )
                resp.delete_cookie(discord_auth.PORTAL_COOKIE_NAME)
                return resp

        updated = store.activate_discord_lease(did)
        if updated is None:
            return JSONResponse({"ok": False, "message": "用户不存在"}, status_code=404)
        act = store.build_activation_snapshot(updated)
        tier = store.get_tier(updated["tier_id"])
        msg = (
            f"饭票续期成功！有效期已刷新为 {act['cycle_days']} 天。"
            if act["required"]
            else "当前站点未开启周期限制，饭票长期有效。"
        )
        return {
            "ok": True,
            "message": msg,
            "activation": act,
            "tier_id": updated["tier_id"],
            "tier_name": tier.get("name", updated["tier_id"]),
        }

    @router.post("/api/portal/rotate-key")
    async def portal_rotate_key(request: Request) -> Any:
        user, deny = await _require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = get_store()
        did = user["discord_id"]
        new_key = store.rotate_discord_key(did)
        if not new_key:
            return JSONResponse({"ok": False, "message": "未找到绑定的密钥"}, status_code=404)
        return {
            "ok": True,
            "key": {
                "key_value": new_key["key_value"],
                "key_preview": new_key["key_preview"],
            },
        }

    @router.post("/api/portal/lookup-key")
    async def portal_lookup_key() -> Any:
        return JSONResponse(
            {
                "ok": False,
                "error": "endpoint_retired",
                "message": "公开查额度接口已关闭，请通过 Discord 验证社区身份登录门户查看个人额度。",
            },
            status_code=410,
        )

    @router.get("/auth/discord/login")
    async def discord_login(request: Request, return_to: str = "/portal") -> Response:
        ip = _resolve_ip(request)
        rl_ok, _rem, retry_after = discord_auth.LOGIN_IP_LIMITER.check_and_hit(
            f"login:{ip}",
            discord_auth.DEFAULT_LOGIN_RPM_PER_IP,
        )
        if not rl_ok:
            msg = quote(f"登录请求过于频繁，请 {retry_after} 秒后再试。")
            return RedirectResponse(url=f"/portal?reason=rate_limited&error={msg}", status_code=302)

        store = get_store()
        if store.is_maintenance_closed():
            msg = quote(store.get_maintenance_message())
            return RedirectResponse(url=f"/portal?reason=site_maintenance&error={msg}", status_code=302)
        client_id = store.get_setting("discord_client_id", "").strip()
        client_secret = store.get_setting("discord_client_secret", "").strip()
        if not client_id or not client_secret:
            msg = quote("管理员尚未配置 Discord OAuth2 应用，请联系管理员在后台设置。")
            return RedirectResponse(url=f"/portal?reason=discord_not_configured&error={msg}", status_code=302)
        ctx = (request.cookies.get("zy_oauth_ctx") or "").strip()
        has_valid_ctx = 16 <= len(ctx) <= 128 and ctx.isascii()
        if not has_valid_ctx:
            ctx = secrets.token_urlsafe(24)
        ctx_hash = hashlib.sha256(ctx.encode("ascii")).hexdigest()[:24]
        state = discord_auth.issue_oauth_state(return_to=return_to, ctx_hash=ctx_hash)
        url = discord_auth.build_discord_authorize_url(
            client_id=client_id,
            redirect_uri=_redirect_uri(request),
            state=state,
        )
        resp = RedirectResponse(url=url, status_code=302, headers={"Cache-Control": "no-store"})
        if not has_valid_ctx:
            resp.set_cookie(
                "zy_oauth_ctx", ctx, max_age=86400 * 30, httponly=True,
                path="/", secure=is_https_request(request), samesite="lax",
            )
        digest = hashlib.sha256(state.encode()).hexdigest()
        resp.set_cookie(
            f"zy_oauth_{digest[:16]}", digest, max_age=600, httponly=True,
            path="/", secure=is_https_request(request), samesite="lax",
        )
        return resp

    @router.get("/auth/discord/callback")
    async def discord_callback(request: Request, code: str = "", state: str = "", error: str = "") -> Response:
        if state.startswith("admin.") and admin_oauth_callback:
            return await admin_oauth_callback(request, code, state, error)
        if get_store().is_maintenance_closed():
            msg = quote(get_store().get_maintenance_message())
            return RedirectResponse(url=f"/portal?reason=site_maintenance&error={msg}", status_code=302)
        if error:
            msg = quote(f"Discord 授权已取消（{error}）")
            return RedirectResponse(url=f"/portal?reason=oauth_cancelled&error={msg}", status_code=302)
        digest = hashlib.sha256(state.encode()).hexdigest()
        cookie_name = f"zy_oauth_{digest[:16]}"
        binding = request.cookies.get(cookie_name, "")
        ctx = (request.cookies.get("zy_oauth_ctx") or "").strip()
        expected_ctx = discord_auth.peek_oauth_state_ctx(state)
        cookie_bound = (binding.isascii() and hmac.compare_digest(binding, digest)) or (
            bool(expected_ctx) and ctx.isascii() and hmac.compare_digest(
                hashlib.sha256(ctx.encode("ascii")).hexdigest()[:24], expected_ctx
            )
        )
        msg = quote("登录状态已过期或已使用，请重新点击 Discord 登录。")
        invalid = RedirectResponse(url=f"/portal?reason=invalid_oauth_state&error={msg}", status_code=302)
        if discord_auth.is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        if not code.strip() or not cookie_bound:
            return invalid
        client = get_http_client()
        if client is None:
            msg = quote("网关尚未初始化完成，请稍后重试。")
            return RedirectResponse(url=f"/portal?reason=discord_api_error&error={msg}", status_code=302)
        store = get_store()
        state_ok, return_to = discord_auth.consume_oauth_state(state, store=store)
        if not state_ok:
            return invalid
        await store.peer.sync_admin(notify=True)
        outcome = await discord_auth.complete_discord_oauth_detailed(
            client=client,
            store=store,
            code=code,
            redirect_uri=_redirect_uri(request),
        )
        if not outcome.ok or outcome.user is None:
            rc = quote(outcome.reason_code or "discord_access_required")
            resp = RedirectResponse(url=f"/portal?reason={rc}&error={quote(outcome.message)}", status_code=302)
            resp.delete_cookie(cookie_name, path="/")
            return resp
        session_val = discord_auth.issue_portal_session(
            outcome.user["discord_id"],
            session_ver=int(outcome.user.get("session_ver", 1)),
        )
        sep = "&" if "?" in return_to else "?"
        resp = RedirectResponse(url=f"{return_to}{sep}login=success", status_code=302)
        resp.delete_cookie(cookie_name, path="/")
        resp.set_cookie(
            key=discord_auth.PORTAL_COOKIE_NAME,
            value=session_val,
            max_age=86400 * 7,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
        )
        return resp

    @router.post("/auth/discord/logout")
    async def discord_logout(request: Request) -> Response:
        if not _same_origin_write(request):
            return JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" in accept:
            resp: Response = JSONResponse({"ok": True})
        else:
            resp = RedirectResponse(url="/portal", status_code=302)
        resp.delete_cookie(discord_auth.PORTAL_COOKIE_NAME)
        return resp

    # ==================================================================
    # 2. Unified Yunma-Kitchen Admin Console & APIs
    # ==================================================================

    @router.get("/admin/zy", response_class=HTMLResponse)
    async def admin_zy_page(request: Request) -> Response:
        if not is_admin_entry(request):
            return JSONResponse({"error": "not found"}, status_code=404)
        if not admin_cookie_ok(request):
            return RedirectResponse(url="/login", status_code=302)
        return HTMLResponse(ADMIN_ZY_HTML)

    @router.get("/__zy/admin/csrf")
    async def admin_csrf(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return {"csrf": get_admin_csrf(request)}

    @router.get("/__zy/admin/overview")
    async def admin_overview(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        store = get_store()
        services = (
            await vps_monitor.check_services_health(
                client,
                upstream_url=get_upstream_url(),
                mihomo_api_url=mihomo_mgr.mihomo_controller_url(),
            )
            if client is not None
            else {}
        )
        peer = store.peer
        peer.local_services = services
        local = await asyncio.to_thread(vps_monitor.local_telemetry, store, sample=True)
        matrix = await _fetch_upstream_matrix()
        remote = peer.remote_telemetry
        if peer.enabled and not remote:
            try:
                remote = await peer.fetch_remote_telemetry()
            except (ValueError, httpx.HTTPError, TimeoutError, KeyError):
                pass
        now = time.time()
        nodes = [dict(local, is_current=True, online=True, last_seen_at=now)]
        previous = {} if remote else store.latest_vps_metrics(remote=True)
        if remote or previous or peer.enabled:
            seen = remote.get("captured_at", previous.get("ts", 0))
            other_role = "secondary" if peer.config.role == "primary" else "primary"
            nodes.append({
                "node_id": remote.get("node_id") or peer.last_peer_node_id or previous.get("node_id") or "peer",
                "role": remote.get("role") or other_role, "is_current": False,
                "online": bool(remote and now-seen <= max(60, peer.config.interval*3)),
                "last_seen_at": seen, "vps": remote.get("vps") or previous,
                "services": remote.get("services") or {},
            })
        primary = peer.designated_primary()
        for node in nodes:
            node["is_primary"] = node["node_id"] == primary
            node["tunnel_state"] = peer.tunnel_state if node["is_current"] else remote.get("tunnel_state")
        nodes.sort(key=lambda n: not n["is_primary"])
        return {"vps": local["vps"], "services": services, "nodes": nodes,
                "summary": store.get_dashboard_summary(), "peer_sync": peer.status(), "matrix": matrix}

    @router.post("/__zy/admin/cluster/primary")
    async def admin_cluster_primary(request: Request):
        if deny := require_admin_api(request):
            return deny
        peer = get_store().peer
        try:
            body = await request.json()
            target = str(body.get("node_id") or "").strip() if isinstance(body, dict) else ""
            status = await peer.switch_primary(target)
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)
        if status["primary_node"] != target:
            return JSONResponse({"ok": False, "message": "主站配置已变更，请刷新后重试"}, status_code=409)
        return {"ok": True, "primary_node": target, "peer_sync": status, "message": f"已将 {target} 设为主站"}

    @router.get("/__zy/admin/vps/history")
    async def admin_vps_history(request: Request, range: str = "24h") -> Any:
        if deny := require_admin_api(request):
            return deny
        store = get_store()
        await asyncio.to_thread(vps_monitor.local_telemetry, store, sample=True)
        return await asyncio.to_thread(store.query_vps_metrics_history, range)

    @router.post("/__zy/admin/rotator/strategy")
    async def admin_set_rotator_strategy(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        hdrs: dict[str, str] = {"X-Relay-Source": "yunma-kitchen"}
        tok = get_upstream_admin_token()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        try:
            r = await client.post(
                f"{get_upstream_url().rstrip('/')}/rotation/strategy",
                headers=hdrs,
                json={"strategy": body.get("strategy")},
                timeout=5.0,
            )
            return JSONResponse(r.json(), status_code=r.status_code)
        except Exception as exc:
            return JSONResponse({"detail": f"无法连接上游: {exc}"}, status_code=502)

    @router.get("/__zy/admin/keys-overview")
    async def admin_keys_overview(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        store = get_store()
        users = store.list_discord_users()
        return {
            "buckets": store.list_buckets(),
            "tiers": store.list_tiers(),
            "discord_users": users,
            **store.ban_summary(users),
            "keys": store.list_keys(),
        }

    @router.post("/__zy/admin/buckets")
    async def admin_upsert_bucket(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        b = get_store().upsert_bucket(
            str(body.get("id") or "").strip(),
            display_name=body.get("display_name"),
            match_patterns=body.get("match_patterns"),
            default_daily_limit=body.get("default_daily_limit"),
            min_claim=body.get("min_claim"),
            max_claim=body.get("max_claim"),
            daily_pool_override=body.get("daily_pool_override"),
            enabled=body.get("enabled", True),
        )
        return {"ok": True, "bucket": b}

    # ------------------------------------------------------------------ Admin 4-Window Weighted Lottery & Appeals APIs

    @router.get("/__zy/admin/lottery/overview")
    async def admin_lottery_overview(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        await _fetch_upstream_matrix()
        return get_store().get_admin_lottery_activity()

    @router.post("/__zy/admin/lottery/config")
    async def admin_set_lottery_config(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        updates: dict[str, Any] = {}
        key_map = {
            "enabled": "lottery_mode_enabled",
            "lottery_mode_enabled": "lottery_mode_enabled",
            "window_times_bjt": "lottery_window_times_bjt",
            "lottery_window_times_bjt": "lottery_window_times_bjt",
            "window_minutes": "lottery_window_minutes",
            "lottery_window_minutes": "lottery_window_minutes",
            "pool_safety_ratio": "lottery_pool_safety_ratio",
            "lottery_pool_safety_ratio": "lottery_pool_safety_ratio",
            "weight_alpha": "lottery_weight_alpha",
            "lottery_weight_alpha": "lottery_weight_alpha",
            "pity_multiplier": "lottery_pity_multiplier",
            "lottery_pity_multiplier": "lottery_pity_multiplier",
            "penalty_factor": "lottery_penalty_factor",
            "lottery_penalty_factor": "lottery_penalty_factor",
        }
        for k, dst in key_map.items():
            if k in (body or {}) and body[k] is not None:
                val = body[k]
                if dst == "lottery_mode_enabled":
                    updates[dst] = "1" if (val is True or str(val).strip() in ("1", "true", "True")) else "0"
                else:
                    updates[dst] = str(val).strip()
        store = get_store()
        if updates:
            store.set_settings(updates)
        return {"ok": True, "config": store.get_lottery_config(), "activity": store.get_admin_lottery_activity()}

    @router.post("/__zy/admin/lottery/windows/{window_idx}/action")
    async def admin_window_action(request: Request, window_idx: int) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("无效的窗口操作")
            if body.get("action") == "settle_now":
                await get_store().peer.pull(quick=True, before_draw=True)
            return get_store().admin_window_action(
                window_idx, str(body.get("action", "")), int(body.get("duration_minutes", 30)),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/bonus-window")
    async def admin_lottery_bonus_window(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json() if (await request.body()) else {}
        mins = int((body or {}).get("duration_minutes") or 30)
        label = str((body or {}).get("label") or "临时加开").strip()
        try:
            res = get_store().admin_open_bonus_window(duration_minutes=mins, label=label)
            return res
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/settle-now")
    async def admin_lottery_settle_now(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        try:
            await get_store().peer.pull(quick=True, before_draw=True)
            return get_store().admin_force_settle_open_window()
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/grant-direct")
    async def admin_lottery_grant_direct(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        did = str((body or {}).get("discord_id") or "").strip()
        bid = str((body or {}).get("bucket_id") or "").strip()
        quota = int((body or {}).get("quota") or 10)
        if not did or not bid:
            return JSONResponse({"detail": "缺少 discord_id 或 bucket_id"}, status_code=400)
        res = get_store().grant_direct_ticket(did, bid, quota)
        return {"ok": True, "grant": res}

    @router.get("/__zy/admin/appeals")
    async def admin_list_appeals(request: Request, status: str = "all") -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return {"ok": True, "items": get_store().list_penalty_appeals(status=status)}

    @router.post("/__zy/admin/appeals/{appeal_id}/resolve")
    async def admin_resolve_appeal(request: Request, appeal_id: int) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            return get_store().resolve_penalty_appeal(
                appeal_id,
                decision=str((body or {}).get("decision") or ""),
                reduce_by=int((body or {}).get("reduce_by") or 1),
                admin_reply=str((body or {}).get("admin_reply") or ""),
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/keys")
    async def admin_create_key(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        exp_hours = body.get("expires_in_hours")
        expires_at = (time.time() + float(exp_hours) * 3600.0) if exp_hours else None
        k = get_store().create_manual_key(
            name=str(body.get("name") or "friend"),
            expires_at=expires_at,
            total_limit=int(body.get("total_limit", UNLIMITED)),
            daily_total_override=body.get("daily_total_override"),
            bucket_limits_override=body.get("bucket_limits_override"),
            rpm_override=body.get("rpm_override"),
            allowed_models=body.get("allowed_models") or [],
            allowed_account_tiers=body.get("allowed_account_tiers") or [],
            save_payload=bool(body.get("save_payload", False)),
        )
        return {"ok": True, "key": k}

    @router.patch("/__zy/admin/keys/{key_row_id}")
    async def admin_patch_key(request: Request, key_row_id: int) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        updated = get_store().update_key(key_row_id, body or {})
        if not updated:
            return JSONResponse({"detail": "Key 不存在"}, status_code=404)
        return {"ok": True, "key": updated}

    @router.delete("/__zy/admin/keys/{key_row_id}")
    async def admin_delete_key(request: Request, key_row_id: int) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        ok = get_store().delete_key(key_row_id)
        if not ok:
            return JSONResponse({"detail": "Key 不存在"}, status_code=404)
        return {"ok": True}

    @router.post("/__zy/admin/discord-users/batch")
    async def admin_batch_users(request: Request) -> Any:
        if deny := require_admin_api(request):
            return deny
        try:
            body = await request.json()
        except ValueError:
            body = None
        raw = body.get("discord_ids") if isinstance(body, dict) else None
        if not isinstance(raw, list) or not raw or any(
            not isinstance(did, str) or not did.strip() for did in raw
        ):
            return JSONResponse({"detail": "请选择成员"}, status_code=400)
        ids = list(dict.fromkeys(did.strip() for did in raw))
        if len(ids) > 200:
            return JSONResponse({"detail": "每次最多操作 200 名成员"}, status_code=400)
        store = get_store()
        action = body.get("action")
        tier = str(body.get("tier_id") or "").strip()
        patches = {
            "extend": {"extend_activation": True},
            "set_tier": {"tier_id": tier},
            "ban": {"is_banned": True, "ban_reason": str(body.get("ban_reason") or "").strip() or "管理员批量封禁"},
            "unban": {"is_banned": False, "ban_reason": ""},
            "clear_ua_flags": {"clear_ua_flags": True},
        }
        if action not in (*patches, "reset_key", "reverify"):
            return JSONResponse({"detail": "未知的批量操作"}, status_code=400)
        if action == "set_tier" and tier not in {t["id"] for t in store.list_tiers()}:
            return JSONResponse({"detail": "未知的额度等级"}, status_code=400)
        client = get_http_client()
        if action == "reverify" and client is None:
            return JSONResponse({"detail": "HTTP 客户端尚未就绪"}, status_code=503)

        sem = asyncio.Semaphore(6)

        async def apply_one(did):
            async with sem:
                try:
                    if action == "reverify":
                        rev = await discord_auth.reverify_discord_user(
                            client=client, store=store, discord_id=did, force=True)
                        return {"discord_id": did, "ok": bool(rev.ok), "active": rev.active,
                                "reason_code": rev.reason_code, "message": rev.message}
                    if action == "reset_key":
                        changed = await asyncio.to_thread(store.rotate_discord_key, did)
                    else:
                        changed = await asyncio.to_thread(store.update_discord_user, did, patches[action])
                    return {"discord_id": did, "ok": bool(changed),
                            "message": "操作成功" if changed else "成员或密钥不存在"}
                except Exception:
                    return {"discord_id": did, "ok": False, "message": "操作失败"}

        results = await asyncio.gather(*(apply_one(did) for did in ids))
        total = len(ids)
        count = sum(item["ok"] for item in results)
        if count:
            get_store().peer.schedule_notify()
        return {"ok": True, "action": action, "processed": total, "succeeded": count,
                "failed": total-count, "results": results, "message": f"已完成 {count}/{total} 名成员的操作"}

    @router.patch("/__zy/admin/discord-users/{discord_id}")
    async def admin_patch_discord_user(request: Request, discord_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        updated = get_store().update_discord_user(discord_id, body or {})
        if not updated:
            return JSONResponse({"detail": "用户不存在"}, status_code=404)
        get_store().peer.schedule_notify()
        return {"ok": True, "user": updated}

    @router.post("/__zy/admin/discord-users/{discord_id}/reverify")
    async def admin_reverify_discord_user(request: Request, discord_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "HTTP 客户端尚未就绪"}, status_code=503)
        store = get_store()
        rev = await discord_auth.reverify_discord_user(
            client=client,
            store=store,
            discord_id=discord_id,
            force=True,
        )
        if rev.reason_code == "user_not_found":
            return JSONResponse({"detail": "用户不存在"}, status_code=404)
        return {
            "ok": True,
            "verified": bool(rev.ok and rev.active),
            "active": rev.active,
            "reason_code": rev.reason_code,
            "message": rev.message,
            "user": rev.user or store.get_discord_user(discord_id),
        }

    # ------------------------------------------------------------------ Model Security / User-Agent Audit Center

    @router.get("/__zy/admin/model-security")
    async def admin_get_model_security(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return get_store().get_model_security_overview()

    @router.post("/__zy/admin/model-security/policy")
    async def admin_set_model_security_policy(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            pol = get_store().set_ua_security_policy(
                mode=(body or {}).get("mode"),
                denylist_patterns=(body or {}).get("denylist_patterns"),
                allowlist_patterns=(body or {}).get("allowlist_patterns"),
            )
            get_store().peer.schedule_notify()
            return {"ok": True, **pol}
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/model-security/quick-rule")
    async def admin_model_security_quick_rule(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            pol = get_store().apply_ua_quick_rule(
                str((body or {}).get("action") or ""),
                str((body or {}).get("pattern") or ""),
            )
            return {"ok": True, **pol}
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.delete("/__zy/admin/model-security/observed-ua")
    async def admin_delete_observed_ua(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json() if (await request.body()) else {}
        ua = str((body or {}).get("user_agent") or request.query_params.get("user_agent") or "").strip()
        if not ua:
            return JSONResponse({"detail": "缺少 user_agent"}, status_code=400)
        deleted = get_store().delete_observed_ua(ua)
        return {"ok": True, "deleted": deleted, "overview": get_store().get_model_security_overview()}

    @router.post("/__zy/admin/model-security/users/{discord_id}/action")
    async def admin_model_security_user_action(request: Request, discord_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        action = str((body or {}).get("action") or "").strip().lower()
        reason = str((body or {}).get("reason") or "").strip()
        patch: dict[str, Any]
        if action == "ban":
            patch = {"is_banned": True, "ban_reason": reason or "客户端异常（二道贩子聚合器/脚本特征）"}
        elif action == "unban":
            patch = {"is_banned": False, "ban_reason": ""}
        elif action == "clear_flags":
            patch = {"clear_ua_flags": True}
        elif action in ("revoke_lease", "revoke_session"):
            patch = {"revoke_lease": (action == "revoke_lease"), "revoke_session": True}
        elif action == "clear_penalties":
            patch = {"clear_penalties": True}
        elif action == "add_debuff":
            cur_u = get_store().get_discord_user(discord_id)
            if not cur_u:
                return JSONResponse({"detail": "用户不存在"}, status_code=404)
            patch = {
                "penalty_stacks": int(cur_u.get("penalty_stacks", 0)) + 1,
                "freeze_reason": reason or cur_u.get("freeze_reason", ""),
            }
        elif action == "freeze_apply":
            patch = {"application_frozen": True, "freeze_reason": reason or "管理员手动关闭申请窗口"}
        elif action == "unfreeze_apply":
            cur_u = get_store().get_discord_user(discord_id)
            new_st = min(2, int((cur_u or {}).get("penalty_stacks", 0)))
            patch = {"penalty_stacks": new_st, "application_frozen": False, "freeze_reason": ""}
        else:
            return JSONResponse({"detail": f"不支持的操作: {action}"}, status_code=400)
        updated = get_store().update_discord_user(discord_id, patch)
        if not updated:
            return JSONResponse({"detail": "用户不存在"}, status_code=404)
        get_store().peer.schedule_notify()
        return {"ok": True, "user": updated}

    @router.get("/__zy/admin/logs")
    async def admin_logs(request: Request, limit: int = 120, search: str = "") -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        items = get_store().query_logs(search=search or None, limit=limit, include_payload=False)
        return {"items": items}

    @router.get("/__zy/admin/settings")
    async def admin_get_settings(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        data = get_store().get_all_settings(mask_secrets=True)
        data["discord_guild_invite_url"] = ""
        data["computed_discord_redirect_uri"] = _redirect_uri(request)
        data["recommended_discord_redirect_uris"] = _recommended_redirect_uris(request)
        return data

    @router.post("/__zy/admin/discord/verify-config")
    async def admin_verify_discord_config(request: Request) -> Any:
        """Probe Discord OAuth2 endpoint to verify Client ID & Client Secret pair (catches Public Key mix-ups)."""
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"ok": False, "message": "HTTP 客户端尚未就绪"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        store = get_store()
        cid = str((body or {}).get("discord_client_id") or store.get_setting("discord_client_id", "")).strip()
        raw_sec = str((body or {}).get("discord_client_secret") or "").strip()
        csec = (
            store.get_setting("discord_client_secret", "").strip()
            if (not raw_sec or raw_sec.startswith("***"))
            else raw_sec
        )
        if not cid or not csec:
            return JSONResponse(
                {"ok": False, "message": "请先填写 Discord Client ID 与 Client Secret。"},
                status_code=400,
            )
        try:
            r = await client.post(
                f"{discord_auth.DISCORD_API_BASE}/oauth2/token",
                data={
                    "client_id": cid,
                    "client_secret": csec,
                    "grant_type": "authorization_code",
                    "code": "yunma_kitchen_config_probe",
                    "redirect_uri": _redirect_uri(request),
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=10.0,
            )
        except Exception as exc:
            return JSONResponse(
                {"ok": False, "message": f"无法连接 Discord 官方接口（请检查服务器网络/出口）: {exc}"},
                status_code=502,
            )
        err_code = ""
        try:
            err_code = str((r.json() or {}).get("error") or "")
        except Exception:
            pass
        if r.status_code == 401 or err_code == "invalid_client":
            return JSONResponse(
                {
                    "ok": False,
                    "error": "invalid_client",
                    "message": "Client ID 或 Client Secret 不正确！注意：请确认复制的是左侧「OAuth2」页面点 Reset Secret 生成的密钥，而不是 General Information 页面的 Public Key。",
                },
                status_code=400,
            )
        return {
            "ok": True,
            "message": "Discord Client ID 与 Client Secret 校验通过！请确保已在 Discord OAuth2 Redirects 中添加下方推荐回调地址。",
            "recommended_redirect_uris": _recommended_redirect_uris(request),
        }

    @router.post("/__zy/admin/settings")
    async def admin_set_settings(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        if not isinstance(body, dict) or any(k.startswith("admin_") for k in body):
            return JSONResponse({"error": "use admin auth endpoints"}, status_code=400)
        if "cluster_primary_node" in body and body.pop("cluster_primary_node") != get_store().peer.designated_primary():
            return JSONResponse({"error": "use cluster/primary"}, status_code=400)
        get_store().set_settings(body)
        get_store().peer.schedule_notify()
        return {"ok": True}

    # ------------------------------------------------------------------ Built-in FlClash (Full 5-Module Suite)

    @router.get("/__zy/admin/mihomo/services")
    async def admin_services(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return {"ok": True, "services": mihomo_mgr.get_flclash_services_status()}

    @router.post("/__zy/admin/mihomo/services/probe")
    async def admin_probe_services(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            body = await request.json() if await request.body() else {}
            if not isinstance(body, dict):
                raise ValueError("无效的探测参数")
            services = await mihomo_mgr.probe_flclash_services(client, targets=body.get("targets"))
            return {"ok": True, "services": services}
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/__zy/admin/mihomo/status")
    async def admin_mihomo_status(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        st = await mihomo_mgr.get_mihomo_status(client, legacy_url_hint=saved_url)
        st["has_saved_url"] = bool(saved_url or (st.get("profiles", {}).get("count", 0) > 0))
        return st

    @router.post("/__zy/admin/mihomo/mode")
    async def admin_mihomo_set_mode(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        mode = str((body or {}).get("mode") or "").strip().lower()
        ok, msg = await mihomo_mgr.set_outbound_mode(client, mode)
        return JSONResponse({"ok": ok, "mode": mode, "message": msg}, status_code=200 if ok else 400)

    @router.get("/__zy/admin/mihomo/profiles")
    async def admin_mihomo_list_profiles(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        return {"ok": True, **mihomo_mgr.list_profiles(legacy_url_hint=saved_url)}

    @router.post("/__zy/admin/mihomo/profiles/url")
    async def admin_mihomo_save_url_profile(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        url = str((body or {}).get("url") or "").strip()
        name = str((body or {}).get("name") or "").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        auto_min = int((body or {}).get("auto_update_minutes", 720) or 0)
        activate = bool((body or {}).get("activate", True))
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            res = await mihomo_mgr.save_url_profile(
                client,
                url,
                name=name,
                profile_id=pid,
                auto_update_minutes=auto_min,
                activate=activate,
                legacy_url_hint=saved_url,
            )
            if url.startswith(("http://", "https://")) and "..." not in url:
                get_store().set_settings({"mihomo_subscription_url": url})
            return res
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/profiles/yaml")
    async def admin_mihomo_save_yaml_profile(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        yaml_text = str((body or {}).get("yaml") or "").strip()
        name = str((body or {}).get("name") or (body or {}).get("title") or "FlClash 本地配置").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        activate = bool((body or {}).get("activate", True))
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await mihomo_mgr.save_yaml_profile(
                client,
                yaml_text,
                name=name,
                profile_id=pid,
                activate=activate,
                legacy_url_hint=saved_url,
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/profiles/refresh-all")
    async def admin_mihomo_refresh_all_profiles(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        return await mihomo_mgr.refresh_all_profiles(client, legacy_url_hint=saved_url)

    @router.post("/__zy/admin/mihomo/profiles/{profile_id}/activate")
    async def admin_mihomo_activate_profile(request: Request, profile_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await mihomo_mgr.activate_profile(client, profile_id, legacy_url_hint=saved_url)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/profiles/{profile_id}/refresh")
    async def admin_mihomo_refresh_single_profile(request: Request, profile_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await mihomo_mgr.refresh_profile(client, profile_id, legacy_url_hint=saved_url)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.patch("/__zy/admin/mihomo/profiles/{profile_id}")
    async def admin_mihomo_patch_profile(request: Request, profile_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            return await mihomo_mgr.update_profile_metadata(
                profile_id,
                name=(body or {}).get("name"),
                url=(body or {}).get("url"),
                auto_update_minutes=(body or {}).get("auto_update_minutes"),
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/__zy/admin/mihomo/profiles/{profile_id}/yaml")
    async def admin_mihomo_get_profile_yaml(request: Request, profile_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return {"ok": True, **mihomo_mgr.get_profile_raw_yaml(profile_id, legacy_url_hint=saved_url)}
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

    @router.delete("/__zy/admin/mihomo/profiles/{profile_id}")
    async def admin_mihomo_delete_profile(request: Request, profile_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            result = await mihomo_mgr.delete_profile(client, profile_id)
            if result.get("ok"):
                get_store().peer.deleted_file(f"mihomo/profiles/{profile_id}.yaml")
            return result
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/override-rules")
    async def admin_mihomo_save_override_rules(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        raw_rules = (body or {}).get("rules")
        if isinstance(raw_rules, str):
            rules_list = [ln.strip() for ln in raw_rules.splitlines() if ln.strip()]
        elif isinstance(raw_rules, list):
            rules_list = [str(x).strip() for x in raw_rules if str(x).strip()]
        else:
            rules_list = []
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await mihomo_mgr.update_override_rules_and_reload(
                client, rules_list, legacy_url_hint=saved_url
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/subscribe")
    async def admin_mihomo_subscribe(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        url = str((body or {}).get("url") or "").strip()
        name = str((body or {}).get("name") or "").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        saved_url = get_store().get_setting("mihomo_subscription_url", "").strip()
        if not url or url.startswith("***"):
            url = saved_url
        if not url:
            return JSONResponse({"detail": "请先粘贴 FlClash 订阅链接"}, status_code=400)
        try:
            res = await mihomo_mgr.save_url_profile(
                client, url, name=name, profile_id=pid, activate=True, legacy_url_hint=saved_url
            )
            if "..." not in url:
                get_store().set_settings({"mihomo_subscription_url": url})
            return res
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/import-yaml")
    async def admin_mihomo_import_yaml(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        yaml_text = str((body or {}).get("yaml") or "").strip()
        title = str((body or {}).get("title") or (body or {}).get("name") or "FlClash 本地导入配置").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        try:
            return await mihomo_mgr.save_yaml_profile(
                client, yaml_text, name=title, profile_id=pid, activate=True
            )
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/select")
    async def admin_mihomo_select(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        name = str((body or {}).get("name") or "").strip()
        group = str((body or {}).get("group") or "").strip() or None
        flush = bool((body or {}).get("flush_connections", False))
        ok, msg = await mihomo_mgr.select_mihomo_node(client, name, group_name=group)
        if ok:
            store = get_store()
            store.set_settings({"mihomo_selected_node": name})
            store.peer.schedule_mihomo_action({"op": "select", "name": name, "group": group, "flush": flush})
            if flush:
                await mihomo_mgr.close_all_connections(client)
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.get("/__zy/admin/mihomo/connections")
    async def admin_mihomo_connections(request: Request, search: str = "") -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        return await mihomo_mgr.get_active_connections(client, search=search)

    @router.delete("/__zy/admin/mihomo/connections/{conn_id}")
    async def admin_mihomo_close_one_connection(request: Request, conn_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        ok, msg = await mihomo_mgr.close_single_connection(client, conn_id)
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.post("/__zy/admin/mihomo/close-connections")
    async def admin_mihomo_close_connections(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        ok, msg = await mihomo_mgr.close_all_connections(client)
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.post("/__zy/admin/mihomo/test-delay")
    async def admin_mihomo_test_delay(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        target_nodes = (body or {}).get("nodes")
        group = str((body or {}).get("group") or "").strip() or None
        test_url = str((body or {}).get("test_url") or mihomo_mgr.DEFAULT_TEST_URL).strip()
        try:
            timeout_ms = int((body or {}).get("timeout_ms", 2200))
        except (ValueError, TypeError, OverflowError):
            return JSONResponse({"detail": "无效的测速超时"}, status_code=400)
        node_list = [str(x) for x in target_nodes if str(x).strip()] if isinstance(target_nodes, list) else None
        group_delays = {}
        delays = await mihomo_mgr.test_nodes_delay(
            client,
            node_names=node_list,
            group_name=group,
            test_url=test_url,
            timeout_ms=timeout_ms,
            group_delays=group_delays,
        )
        if delays:
            get_store().peer.schedule_mihomo_action({"op": "delays", "delays": delays})
        return {"ok": True, "delays": delays, "group_delays": group_delays, "tested_count": len(delays)}

    @router.get("/__zy/admin/mihomo/probe-targets")
    async def admin_mihomo_probe_targets(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return await mihomo_mgr.probe_ai_targets()

    @router.get("/__zy/admin/mihomo/logs")
    async def admin_mihomo_logs(
        request: Request, level: str = "all", search: str = "", limit: int = 150
    ) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return mihomo_mgr.get_mihomo_logs(level=level, search=search, limit=limit)

    @router.post("/__zy/admin/mihomo/logs/clear")
    async def admin_mihomo_clear_logs(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return mihomo_mgr.clear_mihomo_logs()

    # ------------------------------------------------------------------ Native Upstream Account Pool

    def _up_headers() -> dict[str, str]:
        hdrs: dict[str, str] = {"X-Relay-Source": "yunma-kitchen"}
        tok = get_upstream_admin_token()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        return hdrs

    @router.get("/__zy/admin/pool-capacity")
    @router.put("/__zy/admin/pool-capacity")
    async def admin_pool_capacity(request: Request) -> Response:
        if deny := require_admin_api(request):
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        payload = None
        if request.method == "PUT":
            try:
                body = await request.json()
                payload = body.get("capacity", body) if isinstance(body, dict) else None
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return JSONResponse({"detail": "capacity 必须为对象"}, status_code=400)
        try:
            response = await client.request(
                request.method, f"{get_upstream_url().rstrip('/')}/rotation/capacity",
                headers=_up_headers(), json=payload, timeout=20.0,
            )
            result = response.json()
        except (httpx.HTTPError, ValueError, TimeoutError):
            return JSONResponse({"detail": "无法获取上游容量配置"}, status_code=502)
        if not response.is_success:
            return JSONResponse(result, status_code=response.status_code)
        if not (isinstance(result, dict) and result.get("ok") is True
                and isinstance(result.get("capacity"), dict) and isinstance(result.get("runtime"), dict)):
            return JSONResponse({"detail": "上游容量响应格式错误"}, status_code=502)
        if request.method == "PUT":
            store = get_store()
            store.set_settings({"pool_capacity_json": json.dumps(result["capacity"], ensure_ascii=False)})
            store.peer.schedule_notify()
        return JSONResponse({"ok": True, "capacity": result["capacity"], "runtime": result["runtime"]})


    @router.get("/__zy/admin/accounts")
    async def admin_list_accounts(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            r_acc = await client.get(
                f"{get_upstream_url().rstrip('/')}/api/accounts",
                headers=_up_headers(),
                timeout=5.0,
            )
            r_rot = await client.get(
                f"{get_upstream_url().rstrip('/')}/rotation",
                headers=_up_headers(),
                timeout=5.0,
            )
            accounts = r_acc.json() if r_acc.status_code == 200 else []
            rot_accounts = (r_rot.json() or {}).get("accounts") or {} if r_rot.status_code == 200 else {}
            if isinstance(accounts, list):
                for a in accounts:
                    if isinstance(a, dict):
                        st = rot_accounts.get(str(a.get("id") or "")) or {}
                        a["session_expired"] = bool(st.get("session_expired", False))
                        a["today_total_requests"] = int(st.get("today_total_requests") or 0)
                        a["today_total_tokens"] = int(st.get("today_total_tokens") or 0)
                        a["cooldown_remaining"] = int(st.get("cooldown_remaining") or 0)
                        a["in_flight"] = int(st.get("in_flight") or 0)
                        a["restricted_remaining"] = int(st.get("restricted_remaining") or 0)
                        reason = str(st.get("restricted_reason") or "")
                        a["restricted_reason"] = reason
                        verify = "verify-account" in reason.lower() or "身份验证" in reason
                        a["health_state"] = (
                            "disabled" if not a.get("enabled", True)
                            else "login_required" if a["session_expired"]
                            else "verify_required" if a["restricted_remaining"] > 0 and verify
                            else "restricted" if a["restricted_remaining"] > 0
                            else "cooldown" if a["cooldown_remaining"] > 0
                            else "healthy"
                        )
            matrix = await _fetch_upstream_matrix()
            return {"ok": True, "accounts": accounts, "matrix": matrix}
        except Exception as exc:
            return JSONResponse({"detail": f"连接上游账号池失败: {exc}"}, status_code=502)

    @router.post("/__zy/admin/accounts/probe-import")
    async def admin_probe_import_accounts(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        cookies_raw = str((body or {}).get("cookies") or "").strip()
        name_prefix = str((body or {}).get("name_prefix") or "Google Account").strip()
        auth_user = str((body or {}).get("auth_user") or "").strip()
        email = str((body or {}).get("email") or "").strip()
        if not cookies_raw:
            return JSONResponse({"detail": "请先粘贴 Cookie 内容"}, status_code=400)
        up_payload: dict[str, Any] = {"cookies": cookies_raw, "name_prefix": name_prefix}
        if auth_user:
            up_payload["auth_user"] = auth_user
        if email:
            up_payload["email"] = email
        try:
            r = await client.post(
                f"{get_upstream_url().rstrip('/')}/api/accounts/probe-import",
                headers=_up_headers(),
                json=up_payload,
                timeout=35.0,
            )
            data = r.json() if r.content else {}
            if 200 <= r.status_code < 300:
                get_store().peer.schedule_notify()
            return JSONResponse(data, status_code=r.status_code)
        except Exception as exc:
            return JSONResponse({"detail": f"导入探测失败: {exc}"}, status_code=502)

    @router.post("/__zy/admin/accounts/{account_id}/action")
    async def admin_account_action(request: Request, account_id: str) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        action = str((body or {}).get("action") or "").strip()
        base = get_upstream_url().rstrip("/")
        try:
            if action == "toggle":
                r = await client.post(f"{base}/api/accounts/{account_id}/toggle", headers=_up_headers(), timeout=10.0)
            elif action == "detect_tier":
                r = await client.post(f"{base}/api/accounts/{account_id}/detect-tier", headers=_up_headers(), timeout=20.0)
            elif action == "rotate_cookies":
                r = await client.post(f"{base}/api/accounts/{account_id}/rotate-cookies", headers=_up_headers(), timeout=20.0)
            elif action == "clear_cooldown":
                r = await client.post(
                    f"{base}/rotation/clear-cooldown",
                    headers=_up_headers(),
                    json={"account_id": account_id},
                    timeout=10.0,
                )
            elif action == "delete":
                r = await client.delete(f"{base}/api/accounts/{account_id}", headers=_up_headers(), timeout=10.0)
                if 200 <= r.status_code < 300:
                    clean_id = account_id.removesuffix(".json")
                    peer = get_store().peer
                    for filename in ("auth.json", "meta.json"):
                        peer.deleted_file(f"aistudio/accounts/{clean_id}/{filename}")
            else:
                return JSONResponse({"detail": f"不支持的操作: {action}"}, status_code=400)
            if 200 <= r.status_code < 300 and action in {"delete", "toggle", "detect_tier", "rotate_cookies"}:
                get_store().peer.schedule_notify()
            return JSONResponse(r.json() if r.content else {"ok": r.status_code < 400}, status_code=r.status_code)
        except Exception as exc:
            return JSONResponse({"detail": f"上游操作失败: {exc}"}, status_code=502)

    @router.get("/__zy/admin/accounts/local-login-bat")
    async def admin_download_local_login_bat(request: Request, name_prefix: str = "Google") -> Response:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        from . import local_login_script

        tok_info = local_login_script.issue_sync_token(ttl_seconds=7200, name_prefix=name_prefix)
        proto = "https" if is_https_request(request) else request.url.scheme
        host = request.headers.get("host") or request.url.netloc
        gw_url = f"{proto}://{host}".rstrip("/")
        bat_content = local_login_script.render_windows_bat(
            gateway_url=gw_url,
            sync_token=tok_info["token"],
            name_prefix=name_prefix,
        )
        return Response(
            content=bat_content.encode("utf-8"),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="yunma-kitchen-local-login.bat"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/__zy/admin/accounts/sync-by-token")
    async def admin_sync_accounts_by_token(request: Request) -> Any:
        allowed, _, retry = discord_auth.LOGIN_IP_LIMITER.check_and_hit(
            f"sync:{_resolve_ip(request)}", discord_auth.DEFAULT_LOGIN_RPM_PER_IP,
        )
        if not allowed:
            return JSONResponse({"detail": "同步请求过于频繁"}, status_code=429,
                                headers={"Retry-After": str(retry)})
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"detail": "无效的 JSON 请求"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"detail": "无效的 JSON 请求"}, status_code=400)
        sync_token = str((body or {}).get("sync_token") or "").strip()
        cookies_raw = str((body or {}).get("cookies") or "").strip()
        store = get_store()
        from . import local_login_script

        tok_info = local_login_script.consume_sync_token(sync_token, burn=False, store=store)
        if tok_info is None:
            return JSONResponse(
                {"detail": "同步令牌无效或已过期（有效期 2 小时），请回到后台重新下载一次抓号器。"},
                status_code=401,
            )
        if not cookies_raw:
            return JSONResponse({"detail": "缺少 Cookie 数据"}, status_code=400)
        name_prefix = str((body or {}).get("name_prefix") or tok_info.get("name_prefix") or "Google").strip()
        auth_user = str((body or {}).get("auth_user") or "").strip()
        email = str((body or {}).get("email") or "").strip()
        up_payload: dict[str, Any] = {"cookies": cookies_raw, "name_prefix": name_prefix}
        if auth_user:
            up_payload["auth_user"] = auth_user
        if email:
            up_payload["email"] = email
        try:
            r = await client.post(
                f"{get_upstream_url().rstrip('/')}/api/accounts/probe-import",
                headers=_up_headers(),
                json=up_payload,
                timeout=40.0,
            )
            data = r.json() if r.content else {}
            if 200 <= r.status_code < 300 and isinstance(data, dict) and int(data.get("imported_count") or 0) > 0:
                data["next_sync_token"] = local_login_script.issue_sync_token(
                    ttl_seconds=7200, name_prefix=name_prefix, store=store
                )["token"]
                store.peer.schedule_notify()
            return JSONResponse(data, status_code=r.status_code)
        except Exception:
            return JSONResponse({"detail": "上游导入探测失败"}, status_code=502)

    @router.get("/__zy/admin/extension/download")
    @router.get("/__zy/admin/weblogin/status")
    @router.post("/__zy/admin/weblogin/start")
    @router.post("/__zy/admin/weblogin/stop")
    @router.post("/__zy/admin/weblogin/capture")
    async def retired_account_import(request: Request) -> Response:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        return JSONResponse({"detail": "该导入方式已停用。"}, status_code=410)

    @router.websocket("/__zy/admin/weblogin/ws")
    async def admin_weblogin_ws(ws: WebSocket) -> None:
        if not admin_cookie_ok(ws):  # type: ignore[arg-type]
            await ws.close(code=4401)
            return
        await ws.accept()
        await ws.close(code=4410)

    @router.get("/__zy/admin/tier-reference")
    async def admin_tier_reference(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        matrix = await _fetch_upstream_matrix()
        # 100% aligned with GGGateway ModelQuotaStore & standardized pg-<upstreamModel> 1:1 entries
        live_rows: list[dict[str, Any]] = [
            {"model_id": "pg-gemini-4-carbon", "upstream_id": "gemini-4-carbon", "family": "pg-gemini-4-carbon", "thinking_levels": "low / medium / high", "min_tier": "Ultra (付费)", "free": "—", "plus": "—", "pro": "—", "ultra": "150 次 / 20M tok"},
            {"model_id": "pg-gemini-4-neon", "upstream_id": "gemini-4-neon", "family": "pg-gemini-4-neon", "thinking_levels": "low / medium / high / xhigh", "min_tier": "Pro+ (付费)", "free": "—", "plus": "—", "pro": "50 次 / 15M tok", "ultra": "100 次 / 15M tok"},
            {"model_id": "pg-gemini-3.1-pro-preview", "upstream_id": "gemini-3.1-pro-preview", "family": "pg-gemini-3.1-pro-preview", "thinking_levels": "low / medium / high", "min_tier": "Pro+", "free": "—", "plus": "—", "pro": "50 次 / 13M tok", "ultra": "100 次 / 16M tok"},
            {"model_id": "pg-gemini-4-hydrogen", "upstream_id": "gemini-4-hydrogen", "family": "pg-gemini-4-hydrogen", "thinking_levels": "low / medium / high / xhigh", "min_tier": "Free+", "free": "50 次 / 10M tok", "plus": "50 次 / 10M tok", "pro": "100 次 / 25M tok", "ultra": "150 次 / 35M tok"},
            {"model_id": "pg-gemini-helium", "upstream_id": "gemini-helium", "family": "pg-gemini-helium", "thinking_levels": "minimal / low / medium / high / xhigh", "min_tier": "Free+", "free": "50 次 / 10M tok", "plus": "50 次 / 10M tok", "pro": "100 次 / 25M tok", "ultra": "150 次 / 35M tok"},
            {"model_id": "pg-gemini-3.8-flash", "upstream_id": "gemini-3.8-flash", "family": "pg-gemini-3.8-flash", "thinking_levels": "low / medium / high", "min_tier": "Free+", "free": "50 次 / 5M tok", "plus": "50 次 / 5M tok", "pro": "100 次 / 25M tok", "ultra": "150 次 / 30M tok"},
        ]
        # Probe live discovered models from upstream /v1beta/models to mark live availability
        live_ids: set[str] = set()
        client = get_http_client()
        if client is not None:
            try:
                r = await client.get(
                    f"{get_upstream_url().rstrip('/')}/v1beta/models",
                    headers=_up_headers(),
                    timeout=5.0,
                )
                if r.status_code == 200:
                    for item in (r.json() or {}).get("models") or []:
                        raw_n = str(item.get("name") or "").removeprefix("models/")
                        if raw_n and not raw_n.startswith(("抗截断-", "流式扛截断-")):
                            live_ids.add(normalize_base_model(raw_n))
            except Exception:
                pass
        account_tier_counts = {"Ultra": 0, "Pro": 0, "Free": 0}
        for account in (matrix or {}).get("accounts") or []:
            if not isinstance(account, dict) or not account.get("enabled", True):
                continue
            tier = str(account.get("tier") or "").lower()
            key = "Ultra" if "ultra" in tier else "Pro" if tier == "pro" else "Free"
            account_tier_counts[key] += 1

        tiers = ("Free", "Pro", "Ultra")
        for row in live_rows:
            row["live_discovered"] = (row["upstream_id"] in live_ids) if live_ids else None
            row["tiers"] = {
                k: {"text": row[k.lower()], "available": row[k.lower()] != "—"}
                for k in tiers
            }
        live_ids.intersection_update(row["upstream_id"] for row in live_rows)
        return {
            "account_tier_counts": account_tier_counts,
            "buckets": get_store().list_buckets(),
            "tier_quotas": (matrix or {}).get("tier_quotas") or {},
            "live_model_count": len(live_ids),
            "reference_rows": live_rows,
        }

    # ------------------------------------------------------------------ Native Independent Upstreams (赠金 / 外部 API)

    async def _proxy_upstreams_req(
        request: Request, method: str, path: str, *, json_body: Any = None, timeout: float = 15.0
    ) -> Response:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        client = get_http_client()
        if client is None:
            return JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            r = await client.request(
                method,
                f"{get_upstream_url().rstrip('/')}{path}",
                headers=_up_headers(),
                json=json_body,
                timeout=timeout,
            )
            data = r.json() if r.content else {"ok": r.status_code < 400}
            return JSONResponse(data, status_code=r.status_code)
        except Exception as exc:
            return JSONResponse({"detail": f"独立上游请求失败: {exc}"}, status_code=502)

    @router.get("/__zy/admin/upstreams")
    async def admin_list_upstreams(request: Request) -> Response:
        return await _proxy_upstreams_req(request, "GET", "/api/upstreams")

    async def _sync_upstream_flclash_pin(body: Any) -> None:
        """If an independent upstream binds `outbound_mode == 'flclash'` + `flclash_group`, pin its host in FlClash rules."""
        if not isinstance(body, dict):
            return
        if str(body.get("outbound_mode") or "").strip().lower() != "flclash":
            return
        grp = str(body.get("flclash_group") or "").strip()
        burl = str(body.get("base_url") or "").strip()
        if not grp or "://" not in burl:
            return
        host = burl.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0].strip().lower()
        if not host or host in ("127.0.0.1", "localhost"):
            return
        cur_rules = mihomo_mgr.load_override_rules()
        filtered = [r for r in cur_rules if not r.lower().startswith(f"domain,{host},")]
        new_rule = f"DOMAIN,{host},{grp}"
        if [new_rule, *filtered] != cur_rules:
            client = get_http_client()
            if client is not None:
                try:
                    await mihomo_mgr.update_override_rules_and_reload(client, [new_rule, *filtered])
                except Exception:
                    mihomo_mgr.save_override_rules([new_rule, *filtered])

    @router.post("/__zy/admin/upstreams")
    async def admin_create_upstream(request: Request) -> Response:
        body = await request.json()
        resp = await _proxy_upstreams_req(request, "POST", "/api/upstreams", json_body=body, timeout=25.0)
        if resp.status_code < 400:
            await _sync_upstream_flclash_pin(body)
        return resp

    @router.put("/__zy/admin/upstreams/{upstream_id}")
    async def admin_update_upstream(request: Request, upstream_id: str) -> Response:
        body = await request.json()
        resp = await _proxy_upstreams_req(request, "PUT", f"/api/upstreams/{quote(upstream_id, safe='')}", json_body=body, timeout=25.0)
        if resp.status_code < 400:
            await _sync_upstream_flclash_pin(body)
        return resp

    @router.delete("/__zy/admin/upstreams/{upstream_id}")
    async def admin_delete_upstream(request: Request, upstream_id: str) -> Response:
        return await _proxy_upstreams_req(request, "DELETE", f"/api/upstreams/{quote(upstream_id, safe='')}")

    @router.post("/__zy/admin/upstreams/{upstream_id}/refresh")
    async def admin_refresh_upstream(request: Request, upstream_id: str) -> Response:
        return await _proxy_upstreams_req(request, "POST", f"/api/upstreams/{quote(upstream_id, safe='')}/refresh", timeout=25.0)

    # ------------------------------------------------------------------ Ops & Migration Backup

    @router.get("/__zy/admin/ops/logs")
    async def admin_ops_logs(request: Request, component: str = "gateway", lines: int = 120, node: str = "") -> Any:
        if deny := require_admin_api(request):
            return deny
        peer = get_store().peer
        component = component.strip().lower()
        if component not in vps_monitor.LOG_COMPONENTS:
            return JSONResponse({"detail": "未知的日志组件"}, status_code=400)
        if not node or node == peer.config.node_id:
            content = await asyncio.to_thread(vps_monitor.tail_component_log, component, lines, root=peer.root)
            return {"component": component, "node": peer.config.node_id, "content": content}
        if peer.enabled:
            try:
                data = await peer.fetch_remote_ops_logs(component, lines=lines)
                if node == data["node"]:
                    return data
            except (ValueError, httpx.HTTPError, TimeoutError, KeyError):
                return JSONResponse({"detail": "对端日志暂不可用"}, status_code=502)
        return JSONResponse({"detail": "未知的节点"}, status_code=404)

    @router.post("/__zy/admin/ops/restart")
    async def admin_ops_restart(request: Request) -> Any:
        deny = require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        ok, msg = vps_monitor.restart_systemd_service(str((body or {}).get("component") or ""))
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.get("/__zy/admin/backup/export")
    async def admin_backup_export(request: Request) -> Response:
        deny = require_admin_api(request) or require_stepup(request)
        if deny is not None:
            return deny
        data = backup_mgr.export_migration_tar_bytes(get_store())
        fname = f"yunma-kitchen-migration-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        return Response(
            content=data,
            media_type="application/gzip",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @router.post("/__zy/admin/backup/import")
    async def admin_backup_import(request: Request, file: UploadFile | None = File(None)) -> Any:
        deny = require_admin_api(request) or require_stepup(request)
        if deny is not None:
            return deny
        if file is None:
            return JSONResponse({"detail": "缺少备份文件"}, status_code=422)
        raw = await file.read()
        try:
            res = backup_mgr.import_migration_tar_bytes(raw)
            return res
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    return router
