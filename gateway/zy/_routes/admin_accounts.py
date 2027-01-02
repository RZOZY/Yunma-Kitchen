from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import Response
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect

from .. import admin_auth, routes
from .._db.admin_settings import QUOTA_LOCK_MESSAGE
from .context import RouteContext


_MODELS = {
    "carbon": "gemini-4-carbon",
    "neon": "gemini-4-neon",
    "helium": "gemini-helium",
}
_TIER_DEFAULTS = {
    "carbon": {"ultra": (150, 20_000_000)},
    "neon": {"pro": (50, 15_000_000), "ultra": (100, 13_333_333)},
    "helium": {"free": (50, 10_000_000), "pro": (100, 25_000_000), "ultra": (150, 35_000_000)},
}


def _quota_text(rule):
    if not rule or not rule.get("daily_limit"):
        return "—"
    text = f"{rule['daily_limit']} 次"
    tokens = rule.get("daily_token_limit")
    if type(tokens) is int and tokens > 0:
        amount = f"{tokens // 1_000_000}M" if tokens % 1_000_000 == 0 else str(tokens)
        text += f" / {amount} tok"
    return text


def _reference_rows(quotas):
    rows = []
    for model, upstream in _MODELS.items():
        key = model + "_models"
        editable = {"pro": None}
        for tier, defaults in _TIER_DEFAULTS[model].items():
            tier_dict = quotas.get(tier.title())
            rule = (tier_dict.get(key) if isinstance(tier_dict, dict) else {}) or {}
            editable[tier] = {
                field: rule[field] if type(rule.get(field)) is int and rule[field] > 0 else default
                for field, default in zip(("daily_limit", "daily_token_limit"), defaults)
            }
        plus_dict = quotas.get("Plus")
        rows.append({
            "model_id": "pg-" + upstream, "upstream_id": upstream, "family": "pg-" + upstream,
            "thinking_levels": ("minimal / low / medium / high / xhigh" if model == "helium"
                                else "low / medium / high" + (" / xhigh" if model == "neon" else "")),
            "min_tier": "Ultra (付费)" if model == "carbon" else "Pro+ (付费)" if model == "neon" else "Free",
            "editable": editable,
            "free": _quota_text(editable.get("free")),
            "plus": _quota_text(plus_dict.get(key) if isinstance(plus_dict, dict) else None),
            "pro": _quota_text(editable["pro"]), "ultra": _quota_text(editable["ultra"]),
        })
    return rows


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # ------------------------------------------------------------------ Native Upstream Account Pool

    @router.put("/__zy/admin/pool-capacity")
    @router.put("/__zy/admin/tier-quotas")
    async def reject_quota_write(request: Request) -> Response:
        if deny := deps.require_admin_api(request):
            return deny
        return routes.JSONResponse({"detail": QUOTA_LOCK_MESSAGE}, status_code=403)

    @router.get("/__zy/admin/pool-capacity")
    async def admin_pool_capacity(request: Request) -> Response:
        if deny := deps.require_admin_api(request):
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            response = await client.request(
                "GET", f"{deps.get_upstream_url().rstrip('/')}/rotation/capacity",
                headers=deps.upstream_headers(), timeout=20.0,
            )
            result = response.json()
        except (routes.httpx.HTTPError, ValueError, TimeoutError):
            return routes.JSONResponse({"detail": "无法获取上游容量配置"}, status_code=502)
        if not response.is_success:
            return routes.JSONResponse(result, status_code=response.status_code)
        if not (isinstance(result, dict) and result.get("ok") is True
                and isinstance(result.get("capacity"), dict) and isinstance(result.get("runtime"), dict)):
            return routes.JSONResponse({"detail": "上游容量响应格式错误"}, status_code=502)
        return routes.JSONResponse({"ok": True, "capacity": result["capacity"], "runtime": result["runtime"]})

    @router.get("/__zy/admin/tier-quotas")
    async def admin_tier_quotas(request: Request) -> Response:
        if deny := deps.require_admin_api(request):
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        url = f"{deps.get_upstream_url().rstrip('/')}/rotation/tier-quotas"
        try:
            response = await client.request("GET", url, headers=deps.upstream_headers(), timeout=20.0)
            result = response.json()
        except (routes.httpx.HTTPError, ValueError, TimeoutError):
            return routes.JSONResponse({"detail": "无法获取上游理论上限"}, status_code=502)
        if not response.is_success:
            return routes.JSONResponse(result, status_code=response.status_code)
        if not (isinstance(result, dict) and result.get("ok") is True and isinstance(result.get("tier_quotas"), dict)):
            return routes.JSONResponse({"detail": "上游理论上限响应格式错误"}, status_code=502)
        return routes.JSONResponse(result)

    @router.get("/__zy/admin/accounts")
    async def admin_list_accounts(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            r_acc = await client.get(
                f"{deps.get_upstream_url().rstrip('/')}/api/accounts",
                headers=deps.upstream_headers(),
                timeout=5.0,
            )
            r_rot = await client.get(
                f"{deps.get_upstream_url().rstrip('/')}/rotation",
                headers=deps.upstream_headers(),
                timeout=5.0,
            )
            accounts = r_acc.json() if r_acc.status_code == 200 else []
            rotation = (r_rot.json() or {}) if r_rot.status_code == 200 else {}
            rot_accounts = rotation.get("accounts") or {}
            matrix = await deps.fetch_upstream_matrix(sync_caps=False)
            by_id = {str(row.get("account_id") or row.get("id")).removesuffix(".json"): row
                     for row in (matrix or {}).get("accounts", []) if isinstance(row, dict)}
            for a in accounts:
                if not isinstance(a, dict):
                    continue
                key = str(a.get("id", ""))
                st = {**a, **(rot_accounts.get(key) or rot_accounts.get(key.removesuffix(".json")) or {})}
                cell = by_id.get(key.removesuffix(".json"), {})
                a["tier_checked_at"] = st.get("tier_checked_at") or cell.get("tier_checked_at")
                if "tier_reconcile_status" in st or "tier_reconcile_status" in cell:
                    a["tier_reconcile_status"] = st.get("tier_reconcile_status") or cell.get("tier_reconcile_status")
                for field in ("today_total_requests", "today_total_tokens", "cooldown_remaining",
                              "restricted_remaining", "in_flight"):
                    a[field] = int(st.get(field) or 0)
                a["session_expired"] = bool(st.get("session_expired"))
                a["session_expired_reason"] = str(st.get("session_expired_reason") or "")
                a["last_auth_verified_at"] = float(st.get("last_auth_verified_at") or 0)
                a["last_success_ts"] = float(st.get("last_success_ts") or 0)
                reason = a["restricted_reason"] = str(st.get("restricted_reason") or "")
                verify = "verify-account" in reason.lower() or "身份验证" in reason
                a["verification_required"] = bool(st.get("verification_required", verify and a["restricted_remaining"] > 0))
                a["verification_reason"] = st.get("verification_reason") or (reason if verify else "")
                a["model_cooldowns"] = st.get("model_cooldowns") or {}
                a["health_state"] = st.get("health_state") or (
                    "disabled" if not a.get("enabled", True)
                    else "region_blocked" if rotation.get("region_emergency_stop")
                    else "verification_required" if a["verification_required"]
                    else "session_expired" if a["session_expired"]
                    else "restricted" if a["restricted_remaining"] > 0
                    else "cooldown" if a["cooldown_remaining"] > 0 or a["model_cooldowns"]
                    else "healthy"
                )
            return {"ok": True, "accounts": accounts, "matrix": matrix, **deps.matrix_age(matrix),
                    "region_emergency_stop": bool(rotation.get("region_emergency_stop")),
                    "region_emergency_reason": rotation.get("region_emergency_reason", ""),
                    "region_emergency_at": rotation.get("region_emergency_at", 0)}
        except Exception as exc:
            return routes.JSONResponse({"detail": f"连接上游账号池失败: {exc}"}, status_code=502)

    @router.post("/__zy/admin/accounts/probe-import")
    async def admin_probe_import_accounts(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        cookies_raw = str((body or {}).get("cookies") or "").strip()
        name_prefix = str((body or {}).get("name_prefix") or "Google Account").strip()
        auth_user = str((body or {}).get("auth_user") or "").strip()
        email = str((body or {}).get("email") or "").strip()
        if not cookies_raw:
            return routes.JSONResponse({"detail": "请先粘贴 Cookie 内容"}, status_code=400)
        up_payload: dict[str, Any] = {"cookies": cookies_raw, "name_prefix": name_prefix}
        if auth_user:
            up_payload["auth_user"] = auth_user
        if email:
            up_payload["email"] = email
        try:
            r = await client.post(
                f"{deps.get_upstream_url().rstrip('/')}/api/accounts/probe-import",
                headers=deps.upstream_headers(),
                json=up_payload,
                timeout=35.0,
            )
            data = r.json() if r.content else {}
            if 200 <= r.status_code < 300:
                routes.get_store().peer.schedule_notify()
            return routes.JSONResponse(data, status_code=r.status_code)
        except Exception as exc:
            return routes.JSONResponse({"detail": f"导入探测失败: {exc}"}, status_code=502)

    @router.post("/__zy/admin/accounts/probe-pong")
    async def admin_probe_pong(request: Request) -> Response:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            body = await request.json() if await request.body() else {}
        except ValueError:
            return routes.JSONResponse({"detail": "无效的 JSON 请求"}, status_code=400)
        base = deps.get_upstream_url().rstrip("/")
        try:
            response = await client.post(
                f"{base}/api/accounts/probe-pong", headers=deps.upstream_headers(), json=body, timeout=90.0,
            )
            return routes.JSONResponse(response.json(), status_code=response.status_code)
        except (routes.httpx.HTTPError, ValueError, TimeoutError):
            return routes.JSONResponse({"detail": "上游批量测活失败"}, status_code=502)

    @router.post("/__zy/admin/accounts/{account_id}/action")
    async def admin_account_action(request: Request, account_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        action = str((body or {}).get("action") or "").strip()
        base = deps.get_upstream_url().rstrip("/")
        try:
            if action == "toggle":
                r = await client.post(f"{base}/api/accounts/{account_id}/toggle", headers=deps.upstream_headers(), timeout=10.0)
            elif action == "probe_pong":
                r = await client.post(
                    f"{base}/api/accounts/{account_id}/probe-pong", headers=deps.upstream_headers(), timeout=45.0,
                )
            elif action == "detect_tier":
                r = await client.post(f"{base}/api/accounts/{account_id}/detect-tier", headers=deps.upstream_headers(), timeout=20.0)
            elif action == "rotate_cookies":
                r = await client.post(f"{base}/api/accounts/{account_id}/rotate-cookies", headers=deps.upstream_headers(), timeout=20.0)
            elif action in {"clear_cooldown", "unlock_verification", "clear_emergency_stop"}:
                payload = {"account_id": account_id}
                if action == "unlock_verification":
                    payload.update(clear_auth_flags=True, unlock_verification=True)
                elif action == "clear_emergency_stop":
                    payload["clear_emergency_stop"] = True
                elif body.get("model"):
                    payload["model"] = body["model"]
                r = await client.post(
                    f"{base}/api/rotation/clear-cooldown",
                    headers=deps.upstream_headers(),
                    json=payload,
                    timeout=10.0,
                )
            elif action == "delete":
                r = await client.delete(f"{base}/api/accounts/{account_id}", headers=deps.upstream_headers(), timeout=10.0)
                if 200 <= r.status_code < 300:
                    clean_id = account_id.removesuffix(".json")
                    peer = routes.get_store().peer
                    for filename in ("auth.json", "meta.json"):
                        peer.deleted_file(f"aistudio/accounts/{clean_id}/{filename}")
            else:
                return routes.JSONResponse({"detail": f"不支持的操作: {action}"}, status_code=400)
            if 200 <= r.status_code < 300 and action in {"delete", "toggle", "detect_tier", "rotate_cookies"}:
                routes.get_store().peer.schedule_notify()
            return routes.JSONResponse(r.json() if r.content else {"ok": r.status_code < 400}, status_code=r.status_code)
        except Exception as exc:
            return routes.JSONResponse({"detail": f"上游操作失败: {exc}"}, status_code=502)

    @router.get("/__zy/admin/accounts/local-login-bat")
    async def admin_download_local_login_bat(request: Request, name_prefix: str = "Google") -> Response:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        from .. import local_login_script

        tok_info = local_login_script.issue_sync_token(ttl_seconds=7200, name_prefix=name_prefix)
        proto = "https" if deps.is_https_request(request) else request.url.scheme
        host = request.headers.get("host") or request.url.netloc
        gw_url = f"{proto}://{host}".rstrip("/")
        auth = request.app.state.admin_auth
        _, _, public, _ = auth.domains(request)
        if public and request.url.hostname not in admin_auth.LOOPBACK:
            gw_url = public
        bat_content = local_login_script.render_windows_bat(
            gateway_url=gw_url,
            sync_token=tok_info["token"],
            name_prefix=name_prefix,
        )
        return routes.Response(
            content=bat_content.encode("utf-8"),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="yunma-kitchen-local-login.bat"',
                "Cache-Control": "no-store",
            },
        )

    async def _sync_accounts(request: Request, *, legacy: bool = False) -> Any:
        tok_info = getattr(request.state, "verified_sync_token", None)
        if not isinstance(tok_info, dict):
            if getattr(request.state, "host_class", None) != "loopback" or "x-zy-sync-token" in request.headers:
                return admin_auth.missing()
            tok_info = None
        allowed, _, retry = routes.discord_auth.LOGIN_IP_LIMITER.check_and_hit(
            f"sync:{deps.resolve_ip(request)}", routes.discord_auth.DEFAULT_LOGIN_RPM_PER_IP,
        )
        if not allowed:
            return routes.JSONResponse({"detail": "同步请求过于频繁"}, status_code=429,
                                headers={"Retry-After": str(retry)})
        from .. import local_login_script

        store = routes.get_store()
        try:
            body = await request.json()
        except ClientDisconnect:
            raise
        except Exception:
            body = None
        if not isinstance(body, dict):
            return routes.JSONResponse({"detail": "无效的 JSON 请求"}, status_code=400) if legacy else admin_auth.missing()
        if tok_info is None:
            sync_token = str(body.get("sync_token") or "").strip()
            tok_info = local_login_script.consume_sync_token(sync_token, burn=False, store=store)
        cookies_raw = str((body or {}).get("cookies") or "").strip()
        if tok_info is None:
            if not legacy:
                return admin_auth.missing()
            return routes.JSONResponse(
                {"detail": "同步令牌无效或已过期（有效期 2 小时），请回到后台重新下载一次抓号器。"},
                status_code=401,
            )
        if not cookies_raw:
            return routes.JSONResponse({"detail": "缺少 Cookie 数据"}, status_code=400)
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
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
                f"{deps.get_upstream_url().rstrip('/')}/api/accounts/probe-import",
                headers=deps.upstream_headers(),
                json=up_payload,
                timeout=40.0,
            )
            data = r.json() if r.content else {}
            if 200 <= r.status_code < 300 and isinstance(data, dict) and int(data.get("imported_count") or 0) > 0:
                data["next_sync_token"] = local_login_script.issue_sync_token(
                    ttl_seconds=7200, name_prefix=name_prefix, store=store
                )["token"]
                store.peer.schedule_notify()
            return routes.JSONResponse(data, status_code=r.status_code)
        except Exception:
            return routes.JSONResponse({"detail": "上游导入探测失败"}, status_code=502)

    @router.post("/api/portal/account-sync")
    async def admin_sync_accounts_public(request: Request) -> Any:
        return await _sync_accounts(request)

    @router.post("/__zy/admin/accounts/sync-by-token")
    async def admin_sync_accounts_by_token(request: Request) -> Any:
        return await _sync_accounts(request, legacy=True)

    @router.get("/__zy/admin/extension/download")
    @router.get("/__zy/admin/weblogin/status")
    @router.post("/__zy/admin/weblogin/start")
    @router.post("/__zy/admin/weblogin/stop")
    @router.post("/__zy/admin/weblogin/capture")
    async def retired_account_import(request: Request) -> Response:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return routes.JSONResponse({"detail": "该导入方式已停用。"}, status_code=410)

    @router.websocket("/__zy/admin/weblogin/ws")
    async def admin_weblogin_ws(ws: WebSocket) -> None:
        if not deps.admin_cookie_ok(ws):  # type: ignore[arg-type]
            await ws.close(code=4401)
            return
        await ws.accept()
        await ws.close(code=4410)

    @router.get("/__zy/admin/tier-reference")
    async def admin_tier_reference(request: Request, refresh: bool = False) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        get_api_key = getattr(request.app.state, "get_upstream_api_key", None)
        cached = await deps.tier_reference(store, refresh=refresh, api_key=get_api_key() if get_api_key else "")
        matrix = cached.matrix
        live_rows = _reference_rows(matrix.get("tier_quotas") or {})
        live_ids = cached.live_ids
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
        live_count = sum(row["live_discovered"] is True for row in live_rows)
        return {
            "account_tier_counts": account_tier_counts,
            "buckets": store.list_buckets(),
            "upstream_caps": store._load_cached_upstream_caps(),
            "tier_quotas": matrix.get("tier_quotas") or {},
            "live_model_count": live_count,
            "reference_rows": live_rows,
        }

    @router.get("/__zy/admin/backup/export")
    async def admin_backup_export(request: Request) -> Response:
        deny = deps.require_admin_api(request) or deps.require_stepup(request)
        if deny is not None:
            return deny
        data = routes.backup_mgr.export_migration_tar_bytes(routes.get_store())
        fname = f"yunma-kitchen-migration-{routes.time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        return routes.Response(
            content=data,
            media_type="application/gzip",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @router.post("/__zy/admin/backup/import")
    async def admin_backup_import(request: Request) -> Any:
        deny = deps.require_admin_api(request) or deps.require_stepup(request)
        if deny is not None:
            return deny
        # Parse after both guards and let ClientDisconnect reach the ASGI middleware.
        async with request.form() as form:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                return routes.JSONResponse({"detail": "缺少备份文件"}, status_code=422)
            raw = await file.read()
        try:
            res = routes.backup_mgr.import_migration_tar_bytes(raw)
            return res
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
