from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, UploadFile, WebSocket
from fastapi.responses import Response

from .. import routes
from .context import RouteContext


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # ------------------------------------------------------------------ Native Upstream Account Pool

    def _up_headers() -> dict[str, str]:
        hdrs: dict[str, str] = {"X-Relay-Source": "yunma-kitchen"}
        tok = deps.get_upstream_admin_token()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        return hdrs

    @router.get("/__zy/admin/pool-capacity")
    @router.put("/__zy/admin/pool-capacity")
    async def admin_pool_capacity(request: Request) -> Response:
        if deny := deps.require_admin_api(request):
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        payload = None
        if request.method == "PUT":
            try:
                body = await request.json()
                payload = body.get("capacity", body) if isinstance(body, dict) else None
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return routes.JSONResponse({"detail": "capacity 必须为对象"}, status_code=400)
        try:
            response = await client.request(
                request.method, f"{deps.get_upstream_url().rstrip('/')}/rotation/capacity",
                headers=_up_headers(), json=payload, timeout=20.0,
            )
            result = response.json()
        except (routes.httpx.HTTPError, ValueError, TimeoutError):
            return routes.JSONResponse({"detail": "无法获取上游容量配置"}, status_code=502)
        if not response.is_success:
            return routes.JSONResponse(result, status_code=response.status_code)
        if not (isinstance(result, dict) and result.get("ok") is True
                and isinstance(result.get("capacity"), dict) and isinstance(result.get("runtime"), dict)):
            return routes.JSONResponse({"detail": "上游容量响应格式错误"}, status_code=502)
        if request.method == "PUT":
            store = routes.get_store()
            store.set_settings({"pool_capacity_json": routes.json.dumps(result["capacity"], ensure_ascii=False)})
            store.peer.schedule_notify()
        return routes.JSONResponse({"ok": True, "capacity": result["capacity"], "runtime": result["runtime"]})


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
                headers=_up_headers(),
                timeout=5.0,
            )
            r_rot = await client.get(
                f"{deps.get_upstream_url().rstrip('/')}/rotation",
                headers=_up_headers(),
                timeout=5.0,
            )
            accounts = r_acc.json() if r_acc.status_code == 200 else []
            rotation = (r_rot.json() or {}) if r_rot.status_code == 200 else {}
            rot_accounts = rotation.get("accounts") or {}
            for a in accounts:
                if not isinstance(a, dict):
                    continue
                key = str(a.get("id", ""))
                st = {**a, **(rot_accounts.get(key) or rot_accounts.get(key.removesuffix(".json")) or {})}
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
            matrix = await deps.fetch_upstream_matrix()
            return {"ok": True, "accounts": accounts, "matrix": matrix,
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
                headers=_up_headers(),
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
                f"{base}/api/accounts/probe-pong", headers=_up_headers(), json=body, timeout=90.0,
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
                r = await client.post(f"{base}/api/accounts/{account_id}/toggle", headers=_up_headers(), timeout=10.0)
            elif action == "probe_pong":
                r = await client.post(
                    f"{base}/api/accounts/{account_id}/probe-pong", headers=_up_headers(), timeout=45.0,
                )
            elif action == "detect_tier":
                r = await client.post(f"{base}/api/accounts/{account_id}/detect-tier", headers=_up_headers(), timeout=20.0)
            elif action == "rotate_cookies":
                r = await client.post(f"{base}/api/accounts/{account_id}/rotate-cookies", headers=_up_headers(), timeout=20.0)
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
                    headers=_up_headers(),
                    json=payload,
                    timeout=10.0,
                )
            elif action == "delete":
                r = await client.delete(f"{base}/api/accounts/{account_id}", headers=_up_headers(), timeout=10.0)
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

    @router.post("/__zy/admin/accounts/sync-by-token")
    async def admin_sync_accounts_by_token(request: Request) -> Any:
        allowed, _, retry = routes.discord_auth.LOGIN_IP_LIMITER.check_and_hit(
            f"sync:{deps.resolve_ip(request)}", routes.discord_auth.DEFAULT_LOGIN_RPM_PER_IP,
        )
        if not allowed:
            return routes.JSONResponse({"detail": "同步请求过于频繁"}, status_code=429,
                                headers={"Retry-After": str(retry)})
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            body = await request.json()
        except Exception:
            return routes.JSONResponse({"detail": "无效的 JSON 请求"}, status_code=400)
        if not isinstance(body, dict):
            return routes.JSONResponse({"detail": "无效的 JSON 请求"}, status_code=400)
        sync_token = str((body or {}).get("sync_token") or "").strip()
        cookies_raw = str((body or {}).get("cookies") or "").strip()
        store = routes.get_store()
        from .. import local_login_script

        tok_info = local_login_script.consume_sync_token(sync_token, burn=False, store=store)
        if tok_info is None:
            return routes.JSONResponse(
                {"detail": "同步令牌无效或已过期（有效期 2 小时），请回到后台重新下载一次抓号器。"},
                status_code=401,
            )
        if not cookies_raw:
            return routes.JSONResponse({"detail": "缺少 Cookie 数据"}, status_code=400)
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
            return routes.JSONResponse(data, status_code=r.status_code)
        except Exception:
            return routes.JSONResponse({"detail": "上游导入探测失败"}, status_code=502)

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
    async def admin_tier_reference(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        matrix = await deps.fetch_upstream_matrix()
        # 100% aligned with GGGateway ModelQuotaStore & standardized pg-<upstreamModel> 1:1 entries
        live_rows: list[dict[str, Any]] = [
            {"model_id": "pg-gemini-4-carbon", "upstream_id": "gemini-4-carbon", "family": "pg-gemini-4-carbon", "thinking_levels": "low / medium / high", "min_tier": "Ultra (付费)", "free": "—", "plus": "—", "pro": "—", "ultra": "150 次 / 20M tok"},
            {"model_id": "pg-gemini-4-neon", "upstream_id": "gemini-4-neon", "family": "pg-gemini-4-neon", "thinking_levels": "low / medium / high / xhigh", "min_tier": "Pro+ (付费)", "free": "—", "plus": "—", "pro": "50 次 / 15M tok", "ultra": "100 次 / 15M tok"},
            {"model_id": "pg-gemini-3.1-pro-preview", "upstream_id": "gemini-3.1-pro-preview", "family": "pg-gemini-3.1-pro-preview", "thinking_levels": "low / medium / high", "min_tier": "Pro+", "free": "—", "plus": "—", "pro": "50 次 / 13M tok", "ultra": "100 次 / 16M tok"},
        ]
        # Probe live discovered models from upstream /v1beta/models to mark live availability
        live_ids: set[str] = set()
        client = deps.get_http_client()
        if client is not None:
            try:
                r = await client.get(
                    f"{deps.get_upstream_url().rstrip('/')}/v1beta/models",
                    headers=_up_headers(),
                    timeout=5.0,
                )
                if r.status_code == 200:
                    for item in (r.json() or {}).get("models") or []:
                        raw_n = str(item.get("name") or "").removeprefix("models/")
                        if raw_n and not raw_n.startswith(("抗截断-", "流式扛截断-")):
                            live_ids.add(routes.normalize_base_model(raw_n))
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
            "buckets": routes.get_store().list_buckets(),
            "tier_quotas": (matrix or {}).get("tier_quotas") or {},
            "live_model_count": len(live_ids),
            "reference_rows": live_rows,
        }

    # ------------------------------------------------------------------ Native Independent Upstreams (赠金 / 外部 API)

    async def _proxy_upstreams_req(
        request: Request, method: str, path: str, *, json_body: Any = None, timeout: float = 15.0
    ) -> Response:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            r = await client.request(
                method,
                f"{deps.get_upstream_url().rstrip('/')}{path}",
                headers=_up_headers(),
                json=json_body,
                timeout=timeout,
            )
            data = r.json() if r.content else {"ok": r.status_code < 400}
            return routes.JSONResponse(data, status_code=r.status_code)
        except Exception as exc:
            return routes.JSONResponse({"detail": f"独立上游请求失败: {exc}"}, status_code=502)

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
        cur_rules = routes.mihomo_mgr.load_override_rules()
        filtered = [r for r in cur_rules if not r.lower().startswith(f"domain,{host},")]
        new_rule = f"DOMAIN,{host},{grp}"
        if [new_rule, *filtered] != cur_rules:
            client = deps.get_http_client()
            if client is not None:
                try:
                    await routes.mihomo_mgr.update_override_rules_and_reload(client, [new_rule, *filtered])
                except Exception:
                    routes.mihomo_mgr.save_override_rules([new_rule, *filtered])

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
        resp = await _proxy_upstreams_req(request, "PUT", f"/api/upstreams/{routes.quote(upstream_id, safe='')}", json_body=body, timeout=25.0)
        if resp.status_code < 400:
            await _sync_upstream_flclash_pin(body)
        return resp

    @router.delete("/__zy/admin/upstreams/{upstream_id}")
    async def admin_delete_upstream(request: Request, upstream_id: str) -> Response:
        return await _proxy_upstreams_req(request, "DELETE", f"/api/upstreams/{routes.quote(upstream_id, safe='')}")

    @router.post("/__zy/admin/upstreams/{upstream_id}/refresh")
    async def admin_refresh_upstream(request: Request, upstream_id: str) -> Response:
        return await _proxy_upstreams_req(request, "POST", f"/api/upstreams/{routes.quote(upstream_id, safe='')}/refresh", timeout=25.0)

    # ------------------------------------------------------------------ Ops & Migration Backup

    @router.get("/__zy/admin/ops/logs")
    async def admin_ops_logs(request: Request, component: str = "gateway", lines: int = 120, node: str = "") -> Any:
        if deny := deps.require_admin_api(request):
            return deny
        peer = routes.get_store().peer
        component = component.strip().lower()
        if component not in routes.vps_monitor.LOG_COMPONENTS:
            return routes.JSONResponse({"detail": "未知的日志组件"}, status_code=400)
        if not node or node == peer.config.node_id:
            content = await routes.asyncio.to_thread(routes.vps_monitor.tail_component_log, component, lines, root=peer.root)
            return {"component": component, "node": peer.config.node_id, "content": content}
        if peer.enabled:
            try:
                data = await peer.fetch_remote_ops_logs(component, lines=lines)
                if node == data["node"]:
                    return data
            except (ValueError, routes.httpx.HTTPError, TimeoutError, KeyError):
                return routes.JSONResponse({"detail": "对端日志暂不可用"}, status_code=502)
        return routes.JSONResponse({"detail": "未知的节点"}, status_code=404)

    @router.post("/__zy/admin/ops/restart")
    async def admin_ops_restart(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        ok, msg = routes.vps_monitor.restart_systemd_service(str((body or {}).get("component") or ""))
        return routes.JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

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
    async def admin_backup_import(request: Request, file: UploadFile | None = routes.File(None)) -> Any:
        deny = deps.require_admin_api(request) or deps.require_stepup(request)
        if deny is not None:
            return deny
        if file is None:
            return routes.JSONResponse({"detail": "缺少备份文件"}, status_code=422)
        raw = await file.read()
        try:
            res = routes.backup_mgr.import_migration_tar_bytes(raw)
            return res
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
