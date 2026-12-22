from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from .. import routes
from .context import RouteContext


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # ==================================================================
    # 1. Public Community Charity Portal & Discord OAuth2
    # ==================================================================

    @router.get("/terms", response_class=routes.HTMLResponse)
    async def terms_page() -> HTMLResponse:
        return routes.HTMLResponse(routes.TERMS_HTML)

    @router.get("/privacy", response_class=routes.HTMLResponse)
    async def privacy_page() -> HTMLResponse:
        return routes.HTMLResponse(routes.PRIVACY_HTML)

    def _ensure_portal_oauth_ctx(request: Request, resp: Response) -> str:
        ctx = (request.cookies.get("zy_oauth_ctx") or "").strip()
        if not (16 <= len(ctx) <= 128 and ctx.isascii()):
            ctx = routes.secrets.token_urlsafe(24)
            resp.set_cookie(
                "zy_oauth_ctx", ctx, max_age=86400 * 30, httponly=True,
                path="/", secure=deps.is_https_request(request), samesite="lax",
            )
        return ctx

    @router.get("/", response_class=routes.HTMLResponse)
    @router.get("/portal", response_class=routes.HTMLResponse)
    async def portal_home(request: Request) -> Response:
        if request.url.path == "/" and deps.is_admin_host(request):
            return routes.RedirectResponse("/admin" if deps.admin_cookie_ok(request) else "/login", 302)
        resp = routes.HTMLResponse(routes.PORTAL_HTML)
        _ensure_portal_oauth_ctx(request, resp)
        return resp

    @router.get("/api/portal/gate")
    async def portal_gate_info(request: Request) -> Response:
        store = routes.get_store()
        resp = routes.JSONResponse({"ok": True, **deps.build_gate_info(store)})
        _ensure_portal_oauth_ctx(request, resp)
        return resp

    @router.get("/api/portal/status")
    async def portal_status(request: Request) -> Any:
        _user, deny = await deps.require_portal_user(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        buckets = store.list_buckets()
        matrix = await deps.fetch_upstream_matrix()
        pool_totals = (matrix or {}).get("pool_totals") or {}

        out_buckets = []
        for b in buckets:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            b_norm = routes.normalize_base_model(bid)
            # 1:1 exact upstream quota entry matching (never lumping distinct Flash/Lite models)
            lim_sum = 0
            rem_sum = 0
            avail_accs = 0
            for m_name, pt in pool_totals.items():
                m_norm = routes.normalize_base_model(str(m_name))
                if m_norm == b_norm or routes.resolve_bucket(str(m_name), buckets) == bid:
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
            **routes.quota_clock(),
            "site_title": store.get_setting("site_title", "雲妈小锅饭"),
            "site_announcement": store.get_setting("site_announcement", ""),
            "maintenance_closed": store.is_maintenance_closed(),
            "maintenance_message": store.get_maintenance_message(),
            "discord_guild_name": store.get_setting("discord_guild_name", "类脑ΟΔΥΣΣΕΙΑ"),
            "discord_guild_invite_url": "",
            "public_base_url": deps.public_origin(request),
            "buckets": out_buckets,
        }

    @router.get("/api/portal/me")
    async def portal_me(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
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
            await deps.fetch_upstream_matrix()
        return {
            "logged_in": True,
            "user": {
                "discord_id": user["discord_id"],
                "username": user["username"],
                "global_name": user["global_name"],
                "avatar": user["avatar"],
                "avatar_url": routes.discord_auth.build_discord_avatar_url(user["discord_id"], user["avatar"]),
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
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        q = request.query_params
        try:
            data = await routes.asyncio.to_thread(
                routes.get_store().get_portal_user_records, user["discord_id"],
                range_mode=q.get("range", "current_cycle"), status_filter=q.get("status", "all"),
                protocol=q.get("protocol", ""), model=q.get("model", ""), search=q.get("q", ""), limit=limit,
            )
            return routes.JSONResponse(data, headers={"Cache-Control": "private, no-store"})
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/api/portal/lottery")
    async def portal_get_lottery(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        # Opportunistically refresh upstream pool totals if uninitialized or missing migrated pg-* keys
        store = routes.get_store()
        if not store.has_complete_upstream_caps():
            await deps.fetch_upstream_matrix()
        return store.get_portal_lottery_state(user["discord_id"])

    @router.get("/api/portal/lottery/arena")
    async def portal_lottery_arena(request: Request, sim_bucket: str = "", sim_quota: int = 0):
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        data = await routes.asyncio.to_thread(routes.get_store().get_lottery_arena, user["discord_id"],
                                       sim_bucket=sim_bucket.strip(), sim_quota=sim_quota)
        return routes.JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @router.get("/api/portal/lottery/arena/avatar/{avatar}")
    async def portal_arena_avatar(request: Request, avatar: str):
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        client = deps.get_http_client()
        if client is None or not routes.re.fullmatch(r"(?:a_)?[0-9a-f]{32}", avatar):
            return routes.Response(status_code=404)
        url = routes.get_store().arena_avatar_url(avatar)
        if url:
            try:
                image = await client.get(url, timeout=4, follow_redirects=False)
                mime = image.headers.get("content-type", "").split(";")[0]
                if image.status_code == 200 and mime in {"image/png", "image/webp", "image/gif", "image/jpeg"}:
                    return routes.Response(image.content, media_type=mime, headers={
                        "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})
            except routes.httpx.HTTPError:
                pass
        return routes.Response(status_code=404)

    @router.post("/api/portal/lottery/apply")
    async def portal_lottery_apply(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        body = await request.json()
        bucket_id = str((body or {}).get("bucket_id") or "").strip()
        try:
            req_q = int((body or {}).get("requested_quota") or 0)
        except (TypeError, ValueError):
            return routes.JSONResponse({"ok": False, "message": "申请份额必须是有效整数"}, status_code=400)
        store = routes.get_store()
        if store.is_maintenance_closed():
            return routes.JSONResponse({"ok": False, "error": "site_maintenance", "message": store.get_maintenance_message()}, status_code=503)
        try:
            res = store.submit_or_update_lottery_application(user["discord_id"], bucket_id, req_q)
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/lottery/cancel")
    async def portal_lottery_cancel(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        try:
            res = store.cancel_lottery_application(user["discord_id"])
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/lottery/release")
    async def portal_lottery_release(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        try:
            res = store.release_active_grant(user["discord_id"])
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/appeals")
    async def portal_submit_appeal(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        body = await request.json()
        reason = str((body or {}).get("reason") or "").strip()
        store = routes.get_store()
        try:
            res = store.submit_penalty_appeal(user["discord_id"], reason)
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/activate")
    async def portal_activate_lease(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        did = user["discord_id"]
        client = deps.get_http_client()
        if client is not None:
            rev = await routes.discord_auth.reverify_discord_user(
                client=client,
                store=store,
                discord_id=did,
                force=True,
            )
            if not rev.active and not rev.transient_error and rev.reason_code != "no_oauth_token":
                resp = routes.JSONResponse(
                    {
                        "ok": False,
                        "error": "guild_revoked",
                        "reason": rev.reason_code or "guild_revoked",
                        "message": rev.message or "社区成员或身份组核验未通过，无法续期。",
                    },
                    status_code=403,
                )
                resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME)
                return resp

        updated = store.activate_discord_lease(did)
        if updated is None:
            return routes.JSONResponse({"ok": False, "message": "用户不存在"}, status_code=404)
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
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        did = user["discord_id"]
        new_key = store.rotate_discord_key(did)
        if not new_key:
            return routes.JSONResponse({"ok": False, "message": "未找到绑定的密钥"}, status_code=404)
        return {
            "ok": True,
            "key": {
                "key_value": new_key["key_value"],
                "key_preview": new_key["key_preview"],
            },
        }

    @router.post("/api/portal/lookup-key")
    async def portal_lookup_key() -> Any:
        return routes.JSONResponse(
            {
                "ok": False,
                "error": "endpoint_retired",
                "message": "公开查额度接口已关闭，请通过 Discord 验证社区身份登录门户查看个人额度。",
            },
            status_code=410,
        )

    @router.get("/auth/discord/login")
    async def discord_login(request: Request, return_to: str = "/portal") -> Response:
        ip = deps.resolve_ip(request)
        rl_ok, _rem, retry_after = routes.discord_auth.LOGIN_IP_LIMITER.check_and_hit(
            f"login:{ip}",
            routes.discord_auth.DEFAULT_LOGIN_RPM_PER_IP,
        )
        if not rl_ok:
            msg = routes.quote(f"登录请求过于频繁，请 {retry_after} 秒后再试。")
            return routes.RedirectResponse(url=f"/portal?reason=rate_limited&error={msg}", status_code=302)

        store = routes.get_store()
        if store.is_maintenance_closed():
            msg = routes.quote(store.get_maintenance_message())
            return routes.RedirectResponse(url=f"/portal?reason=site_maintenance&error={msg}", status_code=302)
        client_id = store.get_setting("discord_client_id", "").strip()
        client_secret = store.get_setting("discord_client_secret", "").strip()
        if not client_id or not client_secret:
            msg = routes.quote("管理员尚未配置 Discord OAuth2 应用，请联系管理员在后台设置。")
            return routes.RedirectResponse(url=f"/portal?reason=discord_not_configured&error={msg}", status_code=302)
        ctx = (request.cookies.get("zy_oauth_ctx") or "").strip()
        has_valid_ctx = 16 <= len(ctx) <= 128 and ctx.isascii()
        if not has_valid_ctx:
            ctx = routes.secrets.token_urlsafe(24)
        ctx_hash = routes.hashlib.sha256(ctx.encode("ascii")).hexdigest()[:24]
        state = routes.discord_auth.issue_oauth_state(return_to=return_to, ctx_hash=ctx_hash)
        url = routes.discord_auth.build_discord_authorize_url(
            client_id=client_id,
            redirect_uri=deps.redirect_uri(request),
            state=state,
        )
        resp = routes.RedirectResponse(url=url, status_code=302, headers={"Cache-Control": "no-store"})
        if not has_valid_ctx:
            resp.set_cookie(
                "zy_oauth_ctx", ctx, max_age=86400 * 30, httponly=True,
                path="/", secure=deps.is_https_request(request), samesite="lax",
            )
        digest = routes.hashlib.sha256(state.encode()).hexdigest()
        resp.set_cookie(
            f"zy_oauth_{digest[:16]}", digest, max_age=600, httponly=True,
            path="/", secure=deps.is_https_request(request), samesite="lax",
        )
        return resp

    @router.get("/auth/discord/callback")
    async def discord_callback(request: Request, code: str = "", state: str = "", error: str = "") -> Response:
        if state.startswith("admin.") and deps.admin_oauth_callback:
            return await deps.admin_oauth_callback(request, code, state, error)
        if routes.get_store().is_maintenance_closed():
            msg = routes.quote(routes.get_store().get_maintenance_message())
            return routes.RedirectResponse(url=f"/portal?reason=site_maintenance&error={msg}", status_code=302)
        if error:
            msg = routes.quote(f"Discord 授权已取消（{error}）")
            return routes.RedirectResponse(url=f"/portal?reason=oauth_cancelled&error={msg}", status_code=302)
        digest = routes.hashlib.sha256(state.encode()).hexdigest()
        cookie_name = f"zy_oauth_{digest[:16]}"
        binding = request.cookies.get(cookie_name, "")
        ctx = (request.cookies.get("zy_oauth_ctx") or "").strip()
        expected_ctx = routes.discord_auth.peek_oauth_state_ctx(state)
        cookie_bound = (binding.isascii() and routes.hmac.compare_digest(binding, digest)) or (
            bool(expected_ctx) and ctx.isascii() and routes.hmac.compare_digest(
                routes.hashlib.sha256(ctx.encode("ascii")).hexdigest()[:24], expected_ctx
            )
        )
        msg = routes.quote("登录状态已过期或已使用，请重新点击 Discord 登录。")
        invalid = routes.RedirectResponse(url=f"/portal?reason=invalid_oauth_state&error={msg}", status_code=302)
        if routes.discord_auth.is_oauth_prefetch(request.headers):
            return routes.Response(status_code=204, headers={"Cache-Control": "no-store"})
        if not code.strip() or not cookie_bound:
            return invalid
        client = deps.get_http_client()
        if client is None:
            msg = routes.quote("网关尚未初始化完成，请稍后重试。")
            return routes.RedirectResponse(url=f"/portal?reason=discord_api_error&error={msg}", status_code=302)
        store = routes.get_store()
        state_ok, return_to = routes.discord_auth.consume_oauth_state(state, store=store)
        if not state_ok:
            return invalid
        await store.peer.sync_admin(notify=True)
        outcome = await routes.discord_auth.complete_discord_oauth_detailed(
            client=client,
            store=store,
            code=code,
            redirect_uri=deps.redirect_uri(request),
        )
        if not outcome.ok or outcome.user is None:
            rc = routes.quote(outcome.reason_code or "discord_access_required")
            resp = routes.RedirectResponse(url=f"/portal?reason={rc}&error={routes.quote(outcome.message)}", status_code=302)
            resp.delete_cookie(cookie_name, path="/")
            return resp
        session_val = routes.discord_auth.issue_portal_session(
            outcome.user["discord_id"],
            session_ver=int(outcome.user.get("session_ver", 1)),
        )
        sep = "&" if "?" in return_to else "?"
        resp = routes.RedirectResponse(url=f"{return_to}{sep}login=success", status_code=302)
        resp.delete_cookie(cookie_name, path="/")
        resp.set_cookie(
            key=routes.discord_auth.PORTAL_COOKIE_NAME,
            value=session_val,
            max_age=86400 * 7,
            httponly=True,
            samesite="lax",
            secure=deps.is_https_request(request),
        )
        return resp

    @router.post("/auth/discord/logout")
    async def discord_logout(request: Request) -> Response:
        if not deps.same_origin_write(request):
            return routes.JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" in accept:
            resp: Response = routes.JSONResponse({"ok": True})
        else:
            resp = routes.RedirectResponse(url="/portal", status_code=302)
        resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME)
        return resp
