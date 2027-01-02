from __future__ import annotations

from typing import Any

from cryptography.exceptions import InvalidSignature
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from .. import admin_auth, routes
from .._db.layout_prefs import portal_prefs_subject, valid_subject
from .._db.lottery_ops import WindowChangedError
from .._db.lottery_views import LotteryViewsMixin
from .._db.standing import PreBlacklistError
from .context import RouteContext

_PRIVATE = {"Cache-Control": "private, no-store"}


class _PortalSnapshot(LotteryViewsMixin):
    """Use the existing views without running scheduled draws or penalty decay on a poll."""

    def __init__(self, store):
        self.store = store

    def __getattr__(self, name):
        return getattr(self.store, name)

    def tick_lottery_and_audits(self, *, now):
        pass

    def _decay_locked(self, conn, ts):
        pass

    def _next_regular_end_locked(self, conn, after):
        # Before the scheduler's first tick a new store has no windows yet.
        try:
            return self.store._next_regular_end_locked(conn, after)
        except ValueError:
            return 0


def _lottery_expectation(body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("无效的预期摇号锅次参数")
    if not {"expected_pt_date", "expected_bjt_date", "expected_window_idx"}.intersection(body):
        return {}
    day = body.get("expected_pt_date", body.get("expected_bjt_date"))
    idx = body.get("expected_window_idx")
    if not isinstance(day, str) or type(idx) is not int:
        raise ValueError("无效的预期摇号锅次参数")
    return {"expected_pt_date": day, "expected_window_idx": idx}


def _window_changed(store: Any, did: str, exc: WindowChangedError) -> Response:
    return routes.JSONResponse({
        "ok": False, "code": "window_changed", "message": str(exc),
        "lottery": store.get_portal_lottery_state(did),
    }, status_code=409, headers=_PRIVATE)


async def layout_response(request, *, surface, did=None):
    """Both authenticated surfaces use the same layout wire format."""
    store = routes.get_store()
    key = "user:" + did if surface == "portal" else "admin:global"
    reset = request.method == "POST"
    conflict = False
    try:
        if request.method == "GET":
            snap = await routes.asyncio.to_thread(store.get_layout_prefs, key, surface)
        else:
            body = await request.json() if await request.body() else {}
            if not isinstance(body, dict):
                raise ValueError("无效的布局请求")
            sv = None
            if surface == "portal":
                expected = portal_prefs_subject(did)
                cookie_did, sv = routes.discord_auth.parse_portal_session_full(
                    request.cookies.get(routes.discord_auth.PORTAL_COOKIE_NAME))
                if cookie_did != did or body.get("expected_subject") not in (expected, "user:" + expected):
                    return routes.JSONResponse({"detail": "登录身份已变更，已放弃旧会话布局写入",
                                                "code": "subject_mismatch"}, status_code=409, headers=_PRIVATE)
            snap, conflict = await routes.asyncio.to_thread(
                store.write_layout_prefs, key, surface, body, session_ver=sv, reset=reset)
            if not conflict:
                store.peer.schedule_notify()
    except PermissionError:
        return routes.JSONResponse({"detail": "登录状态已失效"}, status_code=401, headers=_PRIVATE)
    except ValueError:
        return routes.JSONResponse({"detail": "无效的面板布局请求"}, status_code=400, headers=_PRIVATE)
    result = {"ok": True, "conflict": conflict, **snap, "layout_prefs": snap}
    if reset:
        result["message"] = "已恢复默认面板布局"
    return routes.JSONResponse(result, headers=_PRIVATE)


def _portal_key(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "destroyed": row["destroyed"],
        "enabled": row["enabled"],
        "key_value": row["key_value"],
        "key_preview": row["key_preview"],
        "save_payload": not row["destroyed"] and bool(row["save_payload"]),
    }


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # ==================================================================
    # 1. Public Community Charity Portal & Discord OAuth2
    # ==================================================================

    @router.get("/terms", response_class=routes.HTMLResponse)
    async def terms_page() -> HTMLResponse:
        return routes.csp_html_response(routes.TERMS_HTML)

    @router.get("/privacy", response_class=routes.HTMLResponse)
    async def privacy_page() -> HTMLResponse:
        return routes.csp_html_response(routes.PRIVACY_HTML)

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
            # The destination verifies the lease. Root navigation never performs an RPC.
            return routes.RedirectResponse("/admin" if request.cookies.get("gw_admin") else "/login", 302,
                                            headers={"Cache-Control": "no-store"})
        resp = routes.csp_html_response(routes.PORTAL_HTML)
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
        user, deny = await deps.require_portal_user(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        site = deps.site_info(store, preview=True)
        await deps.fetch_upstream_matrix()
        out_buckets = store.portal_pool_status()

        return {
            **routes.quota_clock(),
            **site,
            "discord_guild_name": store.get_setting("discord_guild_name", "类脑ΟΔΥΣΣΕΙΑ"),
            "discord_guild_invite_url": "",
            "public_base_url": deps.public_origin(request),
            "buckets": out_buckets,
        }

    def _portal_claims(request):
        return request.app.state.admin_auth.read(request, admin_auth.PORTAL_LEASE, "portal_lease")

    async def _portal_status(request, user, *, touch=False):
        claims = _portal_claims(request)
        identity = admin_auth.portal_identity(request)
        binding = request.state.browser_bind_hash
        store = routes.get_store()
        if (identity and identity["did"] == user["discord_id"] and identity["sv"] == int(user["session_ver"])
                and getattr(request.state, "browser_cookie_valid", False)):
            fields = {}
            if (claims.get("did") == identity["did"] and claims.get("sv") == identity["sv"]
                    and claims.get("browser_bind_hash") == binding and claims.get("lease_id")
                    and "write_epoch" in claims):
                fields = admin_auth.lease_fields(claims)
            result = await admin_auth.rpc(store, "verify_portal_admin", **identity, **fields, touch=touch,
                                          browser_bind_hash=binding, allow_trusted_browser=True,
                                          **(admin_auth.device_info(request) if touch else {}))
            if result:
                return result["state"], result["lease"]
        return await admin_auth.auth_state(store, read_only=not touch), None

    def _clear_invalid(request, resp):
        auth = getattr(request.app.state, "admin_auth", None)
        ec = getattr(getattr(auth, "gw", None), "edge_check", None)
        if admin_auth.PORTAL_LEASE in request.cookies or ("gw_admin" in request.cookies and ec and ec.is_public_host(request)):
            admin_auth.clear_admin_cookies(resp, deps.is_https_request(request))

    def _terminal(request, state, lease=None):
        auth = request.app.state.admin_auth
        parent, legacy = auth.key_groups(request, routes.get_store().list_admin_passkeys())
        available = admin_auth.methods(state)
        admin_origin = auth.domains(request)[3]
        admin_login_url = (admin_origin + "/login") if admin_origin else ""
        return dict(eligible=True, unlocked=bool(lease), unlock_expires_at=lease["expires_at"] if lease else 0.0,
                    two_fa_configured=bool(available), has_legacy_only_passkey=bool(legacy and not parent),
                    methods=[m for m in available if m != "passkey" or parent],
                    admin_login_url=admin_login_url)

    @router.post("/api/portal/admin/unlock/totp")
    @router.post("/api/portal/admin/unlock/passkey/options")
    @router.post("/api/portal/admin/unlock/passkey/verify")
    @router.post("/api/portal/admin/bridge")
    @router.post("/api/portal/admin/touch")
    @router.post("/api/portal/admin/lock")
    async def portal_admin(request: Request) -> Response:
        user, deny = await deps.require_portal_user(request)
        if deny is not None:
            return deny
        auth = request.app.state.admin_auth
        gw = auth.gw
        _, _, public, admin_origin = auth.domains(request)
        store = routes.get_store()
        did = user["discord_id"]
        if (user["is_banned"] or not user["is_admin"] or not deps.same_origin_write(request)
                or not public or auth.origin(request) != public):
            return admin_auth.failure("拒绝访问", 403)
        rate = gw._client_ip(request) + ":admin-mfa"
        op = request.url.path.rsplit("/", 1)[-1]
        if op in ("totp", "options", "verify") and gw._login_blocked(rate):
            return admin_auth.failure("验证次数过多，请稍后重试", 429)
        identity = admin_auth.portal_identity(request)
        if not identity or identity["did"] != did or identity["sv"] != int(user["session_ver"]):
            return admin_auth.failure("拒绝访问", 403)
        if op == "touch":
            _, lease = await _portal_status(request, user, touch=True)
            if not lease:
                return admin_auth.clear_admin_cookies(admin_auth.locked(), deps.is_https_request(request))
            resp = routes.JSONResponse({"ok": True, "unlocked": True, "unlock_expires_at": lease["expires_at"]},
                                       headers=_PRIVATE)
            await auth.renew_cookies(request, resp, lease, portal=True)
            return resp
        state = await admin_auth.auth_state(store) if op != "bridge" else None
        if state and (not store.is_admin_discord(did) or state["admin_discord_id"].strip() != did):
            return admin_auth.failure("拒绝访问", 403)
        if op == "lock":
            await admin_auth.revoke(request, _portal_claims(request).get("lease_id", ""))
            return admin_auth.clear_admin_cookies(admin_auth.success(ok=True), deps.is_https_request(request))
        try:
            body = await request.json() if await request.body() else {}
            target = body.get("target_tab", "accounts" if op == "bridge" else None)
            if target not in routes.discord_auth.ADMIN_TABS and (target is not None or op == "bridge"):
                raise ValueError()
        except (ValueError, AttributeError, RecursionError):
            return admin_auth.failure("无效的请求或管理页面", 400)

        if op == "bridge":
            _, lease = await _portal_status(request, user, touch=True)
            if not lease:
                return admin_auth.clear_admin_cookies(admin_auth.locked(), deps.is_https_request(request))
        else:
            terminal = _terminal(request, state)
            if not terminal["two_fa_configured"]:
                return routes.JSONResponse({"ok": False, "code": "two_fa_setup_required",
                                            "admin_login_url": terminal["admin_login_url"]}, 403, headers=_PRIVATE)
            if terminal["has_legacy_only_passkey"] and "totp" not in terminal["methods"]:
                return routes.JSONResponse({"ok": False, "code": "legacy_passkey_admin_host_only",
                                            "admin_login_url": terminal["admin_login_url"]}, 409, headers=_PRIVATE)
            ver = int(state["admin_sessions_ver"])
            binding = admin_auth.token_hash(request.cookies[routes.discord_auth.PORTAL_COOKIE_NAME])
            if op == "options":
                if gw._login_blocked(rate + ":options"):
                    return admin_auth.failure("请求次数过多，请稍后重试", 429)
                gw._login_fail(rate + ":options")
                return auth.passkey_options(request, body, store, ver, "wa_portal", binding)
            try:
                if op == "totp":
                    encrypted = state["admin_totp_secret_enc"]
                    if not encrypted:
                        raise ValueError()
                    secret = admin_auth.token_crypto.decrypt_secret(encrypted, aad=admin_auth.TOTP_AAD)
                    step = admin_auth.verify_totp(secret, body.get("code"))
                    await admin_auth.change(store, ver, otp=("admin_totp_secret_enc", encrypted, step))
                else:
                    ticket = auth.challenge(request, body, ver, "wa_portal", binding)
                    assertion = admin_auth.assertion(store, body["credential"], ticket)
                    await admin_auth.change(store, ver, ticket=ticket, assertion=assertion)
            except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature, OverflowError, RecursionError):
                gw._login_fail(rate)
                return admin_auth.failure()
            gw._login_success(rate)
            gw._login_success(rate + ":options")
            trust_device = body.get("trust_device") is True
            created = await admin_auth.rpc(store, "create_portal_lease", admin_ver=ver, **identity,
                                           trusted=int(trust_device), ttl=admin_auth.lease_seconds(trust_device),
                                           **admin_auth.device_info(request),
                                           source="portal_totp" if op == "totp" else "portal_passkey",
                                           browser_bind_hash=request.state.browser_bind_hash)
            if not created:
                return admin_auth.clear_admin_cookies(admin_auth.locked(), deps.is_https_request(request))
            lease = created["lease"]

        result = dict(ok=True, unlocked=True, unlock_expires_at=lease["expires_at"])
        same_origin = gw.GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN
        if same_origin:
            result["same_origin_admin"] = True
            if target:
                url = f"/admin/zy?tab={target}"
                result.update(admin_url=url, bridge_url=url)
        elif target and admin_origin:
            ticket = routes.discord_auth.issue_portal_bridge_ticket(did, direction="portal_to_admin",
                                                                    lease=lease, target=target)
            result.update(bridge_url=f"{admin_origin}/__zy/admin/auth/bridge-redeem?ticket={routes.quote(ticket)}",
                          expires_in=30)
        resp = admin_auth.success(**result)
        if op == "bridge" and same_origin:
            await auth.renew_cookies(request, resp, lease, bridge=True)
        else:
            auth.set_portal_lease(request, resp, lease)
        if op in ("totp", "verify"):
            auth.set_browser_cookie(request, resp)
            if same_origin:
                await gw._issue_admin_cookie(resp, request=request, secure=deps.is_https_request(request),
                                             existing_lease=lease, trust_device=trust_device, mfa=True, stepup=True)
        if op == "verify":
            resp.delete_cookie("gw_wa_chal", httponly=True, secure=deps.is_https_request(request))
        return resp

    @router.get("/api/portal/me")
    async def portal_me(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None:
            deny.headers.update(_PRIVATE)
            if deny.status_code == 401:
                _clear_invalid(request, deny)
            return deny
        store = routes.get_store()
        did = user["discord_id"]
        terminal = {}
        lease = None
        if user["is_admin"] and not user["is_banned"]:
            try:
                state, lease = await _portal_status(request, user, touch=False)
                user["is_admin"] = state["admin_discord_id"].strip() == did and store.is_admin_discord(did)
                if user["is_admin"]:
                    terminal["admin_terminal"] = _terminal(request, state, lease)
            except admin_auth.AuthDenied as exc:
                if exc.response.status_code != 503:
                    raise
                terminal["admin_terminal"] = dict(_terminal(request, store.admin_state()), auth_unavailable=True)
        identity = {k: user[k] for k in ("discord_id", "username", "global_name", "avatar", "is_admin",
                                          "user_state", "is_banned", "penalty_stacks")}
        identity["prefs_subject"] = portal_prefs_subject(did)
        snapshot = _PortalSnapshot(store)
        lottery = None if user["is_banned"] else snapshot.get_portal_lottery_state(did)
        notice = snapshot.standing_notice(did)
        identity.update({k: notice[k] for k in ("application_frozen", "penalty_stacks", "code_strike_count") if k in notice})
        if user["is_banned"]:
            resp = routes.JSONResponse({"logged_in": True, "user_state": "banned", "standing_notice": notice,
                                        "user": identity, "ban_info": user["ban_info"]}, headers=_PRIVATE)
            _clear_invalid(request, resp)
            return resp
        key_row = store.get_discord_key(did)
        if not key_row:
            # Key issuance belongs to login, never to a read-only session probe.
            return deps.gate_401(store, clear_cookie=True)
        tier = store.get_tier(user["tier_id"])
        my_status = lottery.get("my_status") or {}
        layout_prefs = (
            await routes.asyncio.to_thread(store.get_layout_prefs, "user:" + did, "portal")
            if valid_subject("user:" + did, "portal")
            else {"surface": "portal", "prefs_subject": identity["prefs_subject"], "subject_gen": 1, "reset_epoch": 0, "items": []}
        )
        resp = routes.JSONResponse({
            **terminal,
            "layout_prefs": layout_prefs,
            "standing_notice": notice,
            "logged_in": True,
            "user_state": user["user_state"],
            "ban_info": store.ban_info(user),
            "user": {
                **identity,
                "guild_id": user["guild_id"],
                "guild_verified_at": user["guild_verified_at"],
                "guild_status": user["guild_status"],
                "roles": user["roles"],
                "tier_id": user["tier_id"],
                "tier_name": tier.get("name", user["tier_id"]),
                "application_frozen": notice.get("application_frozen", False),
                "freeze_reason": my_status.get("freeze_reason", user.get("freeze_reason", "")),
                "daily_loss_streak": my_status.get("daily_loss_streak", 0),
            },
            "activation": store.build_activation_snapshot(user),
            "key": _portal_key(key_row),
            "quota": store.get_quota_snapshot_for_key(key_row),
            "lottery": lottery,
        }, headers=_PRIVATE)

        status = terminal.get("admin_terminal", {})
        if (status.get("unlocked") and lease["trusted"]
                and _portal_claims(request).get("lease_id") != lease["lease_id"]):
            request.app.state.admin_auth.set_portal_lease(request, resp, lease, restore=True)
        elif not status.get("auth_unavailable") and not status.get("unlocked"):
            _clear_invalid(request, resp)
        return resp

    @router.get("/api/portal/layout-prefs")
    @router.put("/api/portal/layout-prefs")
    @router.post("/api/portal/layout-prefs/reset")
    async def portal_layout_prefs(request: Request) -> Response:
        user, deny = await deps.require_portal_user(request)
        if deny is not None:
            deny.headers.update(_PRIVATE)
            return deny
        return await layout_response(request, surface="portal", did=user["discord_id"])

    @router.get("/api/portal/records")
    async def portal_records(request: Request, limit: int = 80) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        q = request.query_params
        store = routes.get_store()
        try:
            data = await routes.asyncio.to_thread(
                store.get_portal_user_records, user["discord_id"],
                range_mode=q.get("range", "current_cycle"), status_filter=q.get("status", "all"),
                protocol=q.get("protocol", ""), model=q.get("model", ""), search=q.get("q", ""), limit=limit,
            )
            return routes.JSONResponse(data, headers={"Cache-Control": "private, no-store"})
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/api/portal/lottery/state")
    @router.get("/api/portal/lottery")
    async def portal_get_lottery(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        # Opportunistically refresh upstream pool totals if uninitialized or missing migrated pg-* keys
        store = routes.get_store()
        if not store.has_complete_upstream_caps():
            await deps.fetch_upstream_matrix()
        state = store.get_portal_lottery_state(user["discord_id"])
        return routes.JSONResponse(state, headers={"Cache-Control": "private, no-store"})

    @router.get("/api/portal/lottery/arena")
    async def portal_lottery_arena(request: Request, sim_bucket: str = "", sim_quota: int = 0):
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        data = await routes.asyncio.to_thread(store.get_lottery_arena, user["discord_id"],
                                              sim_bucket=sim_bucket.strip(), sim_quota=sim_quota)
        return routes.JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @router.get("/api/portal/avatar/{avatar}")
    @router.get("/api/portal/lottery/arena/avatar/{avatar}")
    async def portal_arena_avatar(request: Request, avatar: str):
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        from ..identity import avatar_response
        return await avatar_response(routes.get_store(), deps.get_http_client(), avatar)

    @router.post("/api/portal/lottery/apply")
    async def portal_lottery_apply(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        try:
            body = await request.json()
            expected = _lottery_expectation(body)
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)
        bucket_id = str(body.get("bucket_id") or "").strip()
        try:
            req_q = int(body.get("requested_quota") or 0)
        except (TypeError, ValueError):
            return routes.JSONResponse({"ok": False, "message": "申请份额必须是有效整数"}, status_code=400)
        if store.is_maintenance_closed() and not user["is_admin"]:
            return routes.JSONResponse({"ok": False, "error": "site_maintenance", "message": store.get_maintenance_message()}, status_code=503)
        try:
            res = store.submit_or_update_lottery_application(user["discord_id"], bucket_id, req_q, **expected)
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except PreBlacklistError:
            return deps.pre_blacklist_gate(store)
        except WindowChangedError as exc:
            return _window_changed(store, user["discord_id"], exc)
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/lottery/cancel")
    async def portal_lottery_cancel(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        try:
            body = await request.json() if await request.body() else {}
            res = store.cancel_lottery_application(user["discord_id"], **_lottery_expectation(body))
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except WindowChangedError as exc:
            return _window_changed(store, user["discord_id"], exc)
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/lottery/release")
    async def portal_lottery_release(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        try:
            body = await request.json() if await request.body() else {}
            gid = body.get("grant_id") if isinstance(body, dict) else None
            res = store.release_active_grant(user["discord_id"], grant_id=int(str(gid)) if gid is not None else None)
            store.peer.schedule_notify()
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/appeals")
    async def portal_submit_appeal(request: Request) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        body = await request.json()
        reason = str((body or {}).get("reason") or "").strip()
        try:
            res = store.submit_penalty_appeal(user["discord_id"], reason)
            store.peer.schedule_notify()
            if user["is_banned"]:
                return {**res, "ban_info": store.ban_info(user)}
            return {**res, "lottery": store.get_portal_lottery_state(user["discord_id"])}
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @router.post("/api/portal/activate")
    async def portal_activate_lease(request: Request) -> Any:
        return routes.JSONResponse({"ok": False, "error": "endpoint_retired"}, status_code=410)

    async def _change_portal_key(request: Request, *, destroy: bool) -> Any:
        user, deny = await deps.require_portal_user(request)
        if deny is not None or user is None:
            return deny
        store = routes.get_store()
        replace = store.destroy_discord_key if destroy else store.rotate_discord_key
        try:
            key = replace(user["discord_id"])
        except PreBlacklistError:
            return deps.pre_blacklist_gate(store)
        if not key:
            return routes.JSONResponse({"ok": False, "message": "未找到绑定的密钥"}, status_code=404)
        store.peer.schedule_notify()
        return {"ok": True, "key": _portal_key(key)}

    @router.post("/api/portal/destroy-key")
    async def portal_destroy_key(request: Request) -> Any:
        return await _change_portal_key(request, destroy=True)

    @router.post("/api/portal/rotate-key")
    @router.post("/api/portal/regenerate-key")
    async def portal_rotate_key(request: Request) -> Any:
        return await _change_portal_key(request, destroy=False)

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

    def _portal_login_response(request: Request, user: dict[str, Any], return_to: str) -> Response:
        session = routes.discord_auth.issue_portal_session(
            user["discord_id"], session_ver=int(user.get("session_ver", 1))
        )
        sep = "&" if "?" in return_to else "?"
        resp = routes.RedirectResponse(
            url=f"{return_to}{sep}login=success", status_code=302, headers={"Cache-Control": "no-store"}
        )
        resp.set_cookie(
            routes.discord_auth.PORTAL_COOKIE_NAME, session, max_age=86400 * 7,
            httponly=True, samesite="lax", secure=deps.is_https_request(request),
        )
        return resp

    @router.get("/auth/portal-bridge")
    async def portal_bridge(request: Request, ticket: str = "") -> Response:
        if routes.discord_auth.is_oauth_prefetch(request.headers):
            return routes.Response(status_code=204, headers={"Cache-Control": "no-store"})
        auth = request.app.state.admin_auth
        if auth.origin(request) != auth.domains(request)[2]:
            return admin_auth.missing()
        # This ticket is a navigation hint only. Do not consume a nonce, create
        # an account, pull a peer snapshot, or grant a session on this GET.
        target = "/portal"
        proof = routes.discord_auth.verify_portal_bridge_ticket(ticket, "admin_to_portal")
        identity = admin_auth.portal_identity(request)
        if (proof and identity and proof["did"] == identity["did"]
                and proof["browser_bind_hash"] == request.state.browser_bind_hash):
            store = routes.get_store()
            user = store.get_discord_user(identity["did"])
            if (user and not user["is_banned"] and int(user["session_ver"]) == identity["sv"]
                    and store.is_admin_discord(identity["did"])):
                target += "#" + proof["target_page"]
        return routes.RedirectResponse(target, 302, headers=admin_auth.BRIDGE_HEADERS)

    @router.get("/auth/discord/login")
    async def discord_login(request: Request, return_to: str = "/portal") -> Response:
        if routes.discord_auth.is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        ip = deps.resolve_ip(request)
        rl_ok, _rem, retry_after = routes.discord_auth.LOGIN_IP_LIMITER.check_and_hit(
            f"login:{ip}",
            routes.discord_auth.DEFAULT_LOGIN_RPM_PER_IP,
        )
        if not rl_ok:
            msg = routes.quote(f"登录请求过于频繁，请 {retry_after} 秒后再试。")
            return routes.RedirectResponse(url=f"/portal?reason=rate_limited&error={msg}", status_code=302,
                                            headers={"Cache-Control": "no-store"})

        store = routes.get_store()
        client_id = store.get_setting("discord_client_id", "").strip()
        client_secret = store.get_setting("discord_client_secret", "").strip()
        if not client_id or not client_secret:
            msg = routes.quote("管理员尚未配置 Discord OAuth2 应用，请联系管理员在后台设置。")
            resp = routes.RedirectResponse(url=f"/portal?reason=discord_not_configured&error={msg}",
                                           status_code=302, headers={"Cache-Control": "no-store"})
            resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME, path="/")
            return resp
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
        resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME, path="/")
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
        if routes.discord_auth.is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        if state.startswith("admin.") and deps.admin_oauth_callback:
            return await deps.admin_oauth_callback(request, code, state, error)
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
        invalid = routes.RedirectResponse(url=f"/portal?reason=invalid_oauth_state&error={msg}", status_code=302,
                                                 headers={"Cache-Control": "no-store"})
        if not cookie_bound or not (error or code.strip()):
            return invalid
        store = routes.get_store()
        state_ok, return_to, state_iat, state_seq = routes.discord_auth.consume_oauth_state_with_meta(
            state, store=store)
        if not state_ok:
            return invalid

        # The request cookie is fixed at arrival. A newer tab can start while we await Discord.
        session_iat = routes.discord_auth.parse_portal_session_iat(
            request.cookies.get(routes.discord_auth.PORTAL_COOKIE_NAME))

        def superseded():
            return session_iat > state_iat or state_seq < routes.discord_auth.latest_oauth_sequence(expected_ctx)

        def discard_callback():
            resp = routes.RedirectResponse(url="/portal", status_code=302, headers={"Cache-Control": "no-store"})
            resp.delete_cookie(cookie_name, path="/")
            return resp

        # Only a freshly consumed state bound to this browser can invalidate its session.
        def failed(reason, message):
            resp = routes.RedirectResponse(
                url=f"/portal?reason={routes.quote(reason)}&error={routes.quote(message)}",
                status_code=302, headers={"Cache-Control": "no-store"})
            resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME, path="/")
            resp.delete_cookie(cookie_name, path="/")
            return resp

        if superseded():
            return discard_callback()
        if error:
            return failed("oauth_cancelled", f"Discord 授权已取消（{error}）")
        client = deps.get_http_client()
        if client is None:
            return failed("discord_api_error", "网关尚未初始化完成，请稍后重试。")
        if store.peer.enabled:
            await store.peer.sync_admin(notify=True)
            if superseded():
                return discard_callback()
        outcome = await routes.discord_auth.complete_discord_oauth_detailed(
            client=client,
            store=store,
            code=code,
            redirect_uri=deps.redirect_uri(request),
        )
        if superseded():
            return discard_callback()
        if not outcome.ok or outcome.user is None:
            return failed(outcome.reason_code or "discord_access_required", outcome.message)
        store.peer.schedule_notify()
        resp = _portal_login_response(request, outcome.user, return_to)
        resp.delete_cookie(cookie_name, path="/")
        return resp

    @router.post("/auth/discord/logout")
    async def discord_logout(request: Request) -> Response:
        if not deps.same_origin_write(request):
            return routes.JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)
        identity = admin_auth.portal_identity(request)
        await admin_auth.revoke(request, _portal_claims(request).get("lease_id", ""), reason="portal_logout",
                                portal_tok_hash=identity["portal_tok_hash"] if identity else "")
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" in accept:
            resp: Response = routes.JSONResponse({"ok": True})
        else:
            resp = routes.RedirectResponse(url="/portal", status_code=302, headers={"Cache-Control": "no-store"})
        resp.delete_cookie(routes.discord_auth.PORTAL_COOKIE_NAME, path="/")
        return admin_auth.clear_admin_cookies(resp, deps.is_https_request(request))
