from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from .. import mock_sandbox as sandbox, routes
from ..request_origin import _origin_key
from .context import RouteContext, sandbox_control


def _validate_site_settings(store, updates: dict[str, Any]) -> list[dict[str, Any]] | None:
    if "site_tagline" in updates:
        tagline = updates["site_tagline"]
        if not isinstance(tagline, str) or len(tagline.strip()) > 120:
            raise ValueError("站点标语必须为不超过 120 字的文本")
        updates["site_tagline"] = tagline.strip()
    if "site_announcements_json" in updates:
        items = store.normalize_announcements(updates["site_announcements_json"])
        updates["site_announcements_json"] = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
        return items
    return None


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # ==================================================================
    # 2. Unified Yunma-Kitchen Admin Console & APIs
    # ==================================================================

    def guard_sandbox_write(request: Request):
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        if routes.get_store().mock_sandbox_enabled:
            return {"ok": True, "mock_sandbox": True, "deleted": 0, "processed": 1, "succeeded": 1,
                    "failed": 0, "results": [], "message": "假人沙盒演练成功（零写库保护中）"}
        return None

    @router.get("/__zy/admin/mock-sandbox")
    @router.post("/__zy/admin/mock-sandbox")
    async def admin_mock_sandbox(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return await sandbox_control(request, routes.get_store())

    @router.get("/admin/zy", response_class=routes.HTMLResponse)
    async def admin_zy_page(request: Request) -> Response:
        if not deps.is_admin_entry(request):
            return routes.JSONResponse({"error": "not found"}, status_code=404)
        if not deps.admin_cookie_ok(request):
            return routes.RedirectResponse(url="/login", status_code=302)
        return routes.HTMLResponse(routes.ADMIN_ZY_HTML)

    @router.get("/__zy/admin/csrf")
    async def admin_csrf(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return {"csrf": deps.get_admin_csrf(request)}

    @router.get("/__zy/admin/portal-bridge")
    @router.post("/__zy/admin/portal-bridge")
    async def admin_portal_bridge(request: Request) -> Response:
        navigate = request.method == "GET"
        deny = deps.authorize_admin(request) if navigate else deps.require_admin_api(request)
        if deny is not None:
            return deny
        if navigate:
            site = request.headers.get("sec-fetch-site", "").strip().lower()
            allowed = site in ("", "same-origin", "none")
            if not site and "referer" in request.headers:
                try:
                    expected = _origin_key(deps.request_origin(request))
                    allowed = all(_origin_key(ref) == expected for ref in request.headers.getlist("referer"))
                except ValueError:
                    allowed = False
            if not allowed:
                return routes.JSONResponse({"detail": "拒绝跨源请求"}, status_code=403)

        did = routes.get_store().get_setting("admin_discord_id", "").strip()
        if not did:
            return routes.JSONResponse({"detail": "尚未绑定管理员 Discord ID"}, status_code=400)
        local = (request.url.hostname in {"127.0.0.1", "localhost", "::1"}
                 and "cf-connecting-ip" not in request.headers and "cf-ray" not in request.headers)
        origin = "" if local else deps.public_origin(request)
        ticket = routes.discord_auth.issue_portal_bridge_ticket(did)
        target = f"{origin}/auth/portal-bridge?ticket={routes.quote(ticket)}"
        headers = {"Cache-Control": "no-store"}
        if navigate:
            return routes.RedirectResponse(url=target, status_code=302, headers=headers)
        return routes.JSONResponse({"ok": True, "bridge_url": target, "expires_in": 60}, headers=headers)

    @router.get("/__zy/admin/overview")
    async def admin_overview(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        store = routes.get_store()
        preview = store.mock_sandbox_enabled
        services = (
            await routes.vps_monitor.check_services_health(
                client,
                upstream_url=deps.get_upstream_url(),
                mihomo_api_url=routes.mihomo_mgr.mihomo_controller_url(),
            )
            if client is not None
            else {}
        )
        peer = store.peer
        peer.local_services = services
        local = await routes.asyncio.to_thread(routes.vps_monitor.local_telemetry, store, sample=not preview)
        matrix = await deps.fetch_upstream_matrix(sync_caps=not preview)
        remote = peer.remote_telemetry
        if peer.enabled and not remote:
            try:
                remote = await peer.fetch_remote_telemetry()
            except (ValueError, routes.httpx.HTTPError, TimeoutError, KeyError):
                pass
        now = routes.time.time()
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
                "summary": sandbox.build_mock_dashboard_summary() if preview else store.get_dashboard_summary(),
                "peer_sync": peer.status(), "matrix": matrix,
                **(sandbox.markers(store.mock_portal_scene) if preview else {})}

    @router.post("/__zy/admin/cluster/primary")
    async def admin_cluster_primary(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        peer = routes.get_store().peer
        try:
            body = await request.json()
            target = str(body.get("node_id") or "").strip() if isinstance(body, dict) else ""
            status = await peer.switch_primary(target)
        except ValueError as exc:
            return routes.JSONResponse({"ok": False, "message": str(exc)}, status_code=400)
        if status["primary_node"] != target:
            return routes.JSONResponse({"ok": False, "message": "主站配置已变更，请刷新后重试"}, status_code=409)
        return {"ok": True, "primary_node": target, "peer_sync": status, "message": f"已将 {target} 设为主站"}

    @router.get("/__zy/admin/vps/history")
    async def admin_vps_history(request: Request, range: str = "24h") -> Any:
        if deny := deps.require_admin_api(request):
            return deny
        store = routes.get_store()
        await routes.asyncio.to_thread(routes.vps_monitor.local_telemetry, store, sample=True)
        return await routes.asyncio.to_thread(store.query_vps_metrics_history, range)

    @router.post("/__zy/admin/rotator/strategy")
    async def admin_set_rotator_strategy(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        hdrs: dict[str, str] = {"X-Relay-Source": "yunma-kitchen"}
        tok = deps.get_upstream_admin_token()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        try:
            r = await client.post(
                f"{deps.get_upstream_url().rstrip('/')}/rotation/strategy",
                headers=hdrs,
                json={"strategy": body.get("strategy")},
                timeout=5.0,
            )
            return routes.JSONResponse(r.json(), status_code=r.status_code)
        except Exception as exc:
            return routes.JSONResponse({"detail": f"无法连接上游: {exc}"}, status_code=502)

    @router.get("/__zy/admin/keys-overview")
    async def admin_keys_overview(request: Request, state: str = "all", role_id: str = "", q: str = "") -> Any:
        if deny := deps.require_admin_api(request):
            return deny
        if state not in ("all", "normal", "risk", "banned"):
            return routes.JSONResponse({"detail": "未知的用户状态"}, status_code=400)
        store = routes.get_store()
        if store.mock_sandbox_enabled:
            return sandbox.build_mock_keys_overview(store, state=state, role_id=role_id, q=q)
        return store.keys_overview(state, role_id, q)

    @router.get("/__zy/admin/primary-roles")
    async def admin_get_roles(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        return {"roles": routes.get_store().primary_roles()}

    @router.put("/__zy/admin/primary-roles")
    async def admin_put_roles(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        store = routes.get_store()
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"roles"}:
                raise ValueError("请提供 roles 数组")
            roles = store.normalize_primary_roles(body["roles"])
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        store.set_settings({"discord_primary_roles_json": json.dumps(roles, ensure_ascii=False)})
        store.peer.schedule_notify()
        return {"ok": True, "roles": roles}

    @router.post("/__zy/admin/buckets")
    async def admin_upsert_bucket(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            b = routes.get_store().upsert_bucket(
                str(body.get("id") or "").strip(),
                display_name=body.get("display_name"),
                match_patterns=body.get("match_patterns"),
                default_daily_limit=body.get("default_daily_limit"),
                min_claim=body.get("min_claim"),
                max_claim=body.get("max_claim"),
                daily_pool_override=body.get("daily_pool_override"),
                enabled=body.get("enabled", True),
            )
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        return {"ok": True, "bucket": b}

    # ------------------------------------------------------------------ Admin 4-Window Weighted Lottery & Appeals APIs

    @router.get("/__zy/admin/lottery/overview")
    async def admin_lottery_overview(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        if store.mock_sandbox_enabled:
            return sandbox.build_mock_lottery_activity(store)
        await deps.fetch_upstream_matrix()
        return store.get_admin_lottery_activity()

    @router.post("/__zy/admin/lottery/config")
    async def admin_set_lottery_config(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        updates = {}
        for name in ("window_times_bjt", "window_minutes", "pool_safety_ratio"):
            setting = f"lottery_{name}"
            for key in (name, setting):
                if key in (body or {}) and body[key] is not None:
                    updates[setting] = str(body[key]).strip()
        store = routes.get_store()
        if updates:
            store.set_settings(updates)
        return {"ok": True, "config": store.get_lottery_config(), "activity": store.get_admin_lottery_activity()}

    @router.post("/__zy/admin/lottery/windows/{window_idx}/action")
    async def admin_window_action(request: Request, window_idx: int) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("无效的窗口操作")
            if body.get("action") == "settle_now":
                await routes.get_store().peer.pull(quick=True, before_draw=True)
            return routes.get_store().admin_window_action(
                window_idx, str(body.get("action", "")), int(body.get("duration_minutes", 30)),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/bonus-window")
    async def admin_lottery_bonus_window(request: Request) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        body = await request.json() if (await request.body()) else {}
        mins = int((body or {}).get("duration_minutes") or 30)
        label = str((body or {}).get("label") or "临时加开").strip()
        try:
            res = routes.get_store().admin_open_bonus_window(duration_minutes=mins, label=label)
            return res
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/settle-now")
    async def admin_lottery_settle_now(request: Request) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        try:
            await routes.get_store().peer.pull(quick=True, before_draw=True)
            return routes.get_store().admin_force_settle_open_window()
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/grant-direct")
    async def admin_lottery_grant_direct(request: Request) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求必须为 JSON 对象")
            did = str(body.get("discord_id") or "").strip()
            bid = str(body.get("bucket_id") or "").strip()
            if not did or not bid:
                raise ValueError("缺少 discord_id 或 bucket_id")
            quota = int(body.get("quota") or 10)
            ts = time.time()
            mode = body.get("expire_mode", "cycle")
            minutes = body.get("duration_minutes")
            deadline = float(body.get("expires_at") or 0)
            if deadline and not ts < deadline <= ts + 10080 * 60:
                raise ValueError("到期时间必须在未来七天内")
            if mode == "custom" or (minutes not in (None, "") and int(minutes) > 0):
                if minutes not in (None, "") or not deadline:
                    if not 1 <= int(minutes or 0) <= 10080:
                        raise ValueError("有效期必须为 1 至 10080 分钟")
                    deadline = deadline or ts + int(minutes) * 60.0
                mode = "custom"
            res = routes.get_store().grant_direct_ticket(
                did, bid, quota, expires_at=deadline, expire_mode=mode, duration_minutes=minutes, now=ts,
            )
        except (TypeError, ValueError, OverflowError) as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        routes.get_store().peer.schedule_notify()
        return {"ok": True, "grant": res}

    @router.get("/__zy/admin/appeals")
    async def admin_list_appeals(request: Request, status: str = "all") -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        if store.mock_sandbox_enabled:
            return sandbox.build_mock_appeals(store, status=status)
        return {"ok": True, "items": store.list_penalty_appeals(status=status)}

    @router.post("/__zy/admin/appeals/{appeal_id}/resolve")
    async def admin_resolve_appeal(request: Request, appeal_id: int) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        body = await request.json()
        try:
            return routes.get_store().resolve_penalty_appeal(
                appeal_id,
                decision=str((body or {}).get("decision") or ""),
                reduce_by=int((body or {}).get("reduce_by") or 1),
                admin_reply=str((body or {}).get("admin_reply") or ""),
            )
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/keys")
    async def admin_create_key(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return routes.JSONResponse({"ok": False, "error": "endpoint_retired"}, status_code=410)

    @router.patch("/__zy/admin/keys/{key_row_id}")
    async def admin_patch_key(request: Request, key_row_id: int) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        updated = routes.get_store().update_key(key_row_id, body or {})
        if not updated:
            return routes.JSONResponse({"detail": "Key 不存在"}, status_code=404)
        return {"ok": True, "key": updated}

    @router.delete("/__zy/admin/keys/{key_row_id}")
    async def admin_delete_key(request: Request, key_row_id: int) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return routes.JSONResponse({"ok": False, "error": "endpoint_retired"}, status_code=410)

    @router.post("/__zy/admin/discord-users/batch")
    async def admin_batch_users(request: Request) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        try:
            body = await request.json()
        except ValueError:
            body = None
        raw = body.get("discord_ids") if isinstance(body, dict) else None
        if not isinstance(raw, list) or not raw or any(
            not isinstance(did, str) or not did.strip() for did in raw
        ):
            return routes.JSONResponse({"detail": "请选择成员"}, status_code=400)
        ids = list(dict.fromkeys(did.strip() for did in raw))
        if len(ids) > 200:
            return routes.JSONResponse({"detail": "每次最多操作 200 名成员"}, status_code=400)
        store = routes.get_store()
        action = body.get("action")
        patches = {
            "clear_risk": {"clear_risk": True},
            "clear_penalties": {"clear_penalties": True},
            "ban": {"is_banned": True, "ban_reason": str(body.get("ban_reason") or "").strip() or "管理员批量封禁"},
            "unban": {"is_banned": False, "ban_reason": ""},
            "clear_ua_flags": {"clear_ua_flags": True},
        }
        if action not in (*patches, "reset_key", "reverify", "kick_delete"):
            return routes.JSONResponse({"detail": "未知的批量操作"}, status_code=400)
        client = deps.get_http_client()
        if action == "reverify" and client is None:
            return routes.JSONResponse({"detail": "HTTP 客户端尚未就绪"}, status_code=503)

        sem = routes.asyncio.Semaphore(6)

        async def apply_one(did):
            async with sem:
                try:
                    if action == "reverify":
                        rev = await routes.discord_auth.reverify_discord_user(
                            client=client, store=store, discord_id=did, force=True)
                        return {"discord_id": did, "ok": bool(rev.ok), "active": rev.active,
                                "reason_code": rev.reason_code, "message": rev.message}
                    if action == "kick_delete":
                        changed = await routes.asyncio.to_thread(store.kick_delete, did)
                    elif action == "reset_key":
                        changed = await routes.asyncio.to_thread(store.rotate_discord_key, did)
                    else:
                        changed = await routes.asyncio.to_thread(store.update_discord_user, did, patches[action])
                    return {"discord_id": did, "ok": bool(changed),
                            "message": "操作成功" if changed else "成员或密钥不存在"}
                except Exception:
                    return {"discord_id": did, "ok": False, "message": "操作失败"}

        results = await routes.asyncio.gather(*(apply_one(did) for did in ids))
        total = len(ids)
        count = sum(item["ok"] for item in results)
        if count:
            routes.get_store().peer.schedule_notify()
        return {"ok": True, "action": action, "processed": total, "succeeded": count,
                "failed": total-count, "results": results, "message": f"已完成 {count}/{total} 名成员的操作"}

    @router.patch("/__zy/admin/discord-users/{discord_id}")
    async def admin_patch_discord_user(request: Request, discord_id: str) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        body = await request.json()
        updated = routes.get_store().update_discord_user(discord_id, body or {})
        if not updated:
            return routes.JSONResponse({"detail": "用户不存在"}, status_code=404)
        routes.get_store().peer.schedule_notify()
        return {"ok": True, "user": updated}

    @router.post("/__zy/admin/discord-users/{discord_id}/reverify")
    async def admin_reverify_discord_user(request: Request, discord_id: str) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "HTTP 客户端尚未就绪"}, status_code=503)
        store = routes.get_store()
        rev = await routes.discord_auth.reverify_discord_user(
            client=client,
            store=store,
            discord_id=discord_id,
            force=True,
        )
        if rev.reason_code == "user_not_found":
            return routes.JSONResponse({"detail": "用户不存在"}, status_code=404)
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
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        if store.mock_sandbox_enabled:
            return sandbox.build_mock_model_security(store)
        return store.get_model_security_overview()

    @router.post("/__zy/admin/model-security/policy")
    async def admin_set_model_security_policy(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            pol = routes.get_store().set_ua_security_policy(
                mode=(body or {}).get("mode"),
                denylist_patterns=(body or {}).get("denylist_patterns"),
                allowlist_patterns=(body or {}).get("allowlist_patterns"),
            )
            routes.get_store().peer.schedule_notify()
            return {"ok": True, **pol}
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/model-security/quick-rule")
    async def admin_model_security_quick_rule(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            pol = routes.get_store().apply_ua_quick_rule(
                str((body or {}).get("action") or ""),
                str((body or {}).get("pattern") or ""),
            )
            return {"ok": True, **pol}
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.delete("/__zy/admin/model-security/observed-ua")
    async def admin_delete_observed_ua(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json() if (await request.body()) else {}
        ua = str((body or {}).get("user_agent") or request.query_params.get("user_agent") or "").strip()
        if not ua:
            return routes.JSONResponse({"detail": "缺少 user_agent"}, status_code=400)
        deleted = routes.get_store().delete_observed_ua(ua)
        return {"ok": True, "deleted": deleted, "overview": routes.get_store().get_model_security_overview()}

    @router.post("/__zy/admin/model-security/users/{discord_id}/action")
    async def admin_model_security_user_action(request: Request, discord_id: str) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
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
            cur_u = routes.get_store().get_discord_user(discord_id)
            if not cur_u:
                return routes.JSONResponse({"detail": "用户不存在"}, status_code=404)
            patch = {
                "penalty_stacks": int(cur_u.get("penalty_stacks", 0)) + 1,
                "freeze_reason": reason or cur_u.get("freeze_reason", ""),
            }
        elif action == "freeze_apply":
            patch = {"application_frozen": True, "freeze_reason": reason or "管理员手动关闭申请窗口"}
        elif action == "unfreeze_apply":
            cur_u = routes.get_store().get_discord_user(discord_id)
            new_st = min(2, int((cur_u or {}).get("penalty_stacks", 0)))
            patch = {"penalty_stacks": new_st, "application_frozen": False, "freeze_reason": ""}
        else:
            return routes.JSONResponse({"detail": f"不支持的操作: {action}"}, status_code=400)
        updated = routes.get_store().update_discord_user(discord_id, patch)
        if not updated:
            return routes.JSONResponse({"detail": "用户不存在"}, status_code=404)
        routes.get_store().peer.schedule_notify()
        return {"ok": True, "user": updated}

    @router.get("/__zy/admin/logs")
    async def admin_logs(
        request: Request, limit: int = 120, model: str = "", status: str = "all",
        member: str = "", search: str = "", pt_date: str = "",
    ) -> Any:
        if deny := deps.require_admin_api(request):
            return deny
        store = routes.get_store()
        filters = dict(model=model, status=status, member=member, search=search)
        if store.mock_sandbox_enabled:
            return sandbox.build_mock_admin_logs(store, limit=limit, pt_date=pt_date, **filters)
        items = store.query_logs(limit=limit, pt_date=pt_date, **filters)
        return {"ok": True, "items": items, **store.get_logs_daily_summary(**filters)}

    @router.delete("/__zy/admin/logs")
    @router.post("/__zy/admin/logs/clear")
    async def admin_clear_logs(request: Request) -> Any:
        if (response := guard_sandbox_write(request)) is not None:
            return response
        try:
            body = await request.json() if await request.body() else {}
            if not isinstance(body, dict):
                raise ValueError("请求必须为对象")
            day = request.query_params.get("pt_date", body.get("pt_date"))
            clear = request.query_params.get("all", body.get("all", False))
            if day is not None and not isinstance(day, str):
                raise ValueError("日期格式应为 YYYY-MM-DD")
            deleted = routes.get_store().delete_logs(
                pt_date=day or None, clear_all=str(clear).strip().lower() in ("true", "1"),
            )
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        return {"ok": True, "deleted": deleted}

    @router.get("/__zy/admin/announcements")
    @router.post("/__zy/admin/announcements")
    @router.put("/__zy/admin/announcements")
    async def admin_announcements(request: Request) -> Any:
        if deny := deps.require_admin_api(request):
            return deny
        store = routes.get_store()
        if request.method in ("POST", "PUT"):
            try:
                body = await request.json()
                if not isinstance(body, dict) or "announcements" not in body:
                    raise ValueError("请提供 announcements")
                updates = {"site_announcements_json": body["announcements"], "site_announcement": ""}
                if "site_tagline" in body:
                    updates["site_tagline"] = body["site_tagline"]
                announcements = _validate_site_settings(store, updates)
            except ValueError as exc:
                return routes.JSONResponse({"detail": str(exc)}, status_code=400)
            if store.mock_sandbox_enabled:
                return dict(ok=True, mock_sandbox=True, announcements=announcements,
                            site_tagline=updates.get("site_tagline", ""),
                            message="假人沙盒演练成功（零写库保护中）")
            settings = store.set_settings(updates)
            store.peer.schedule_notify()
            return {"ok": True, "announcements": announcements, "site_tagline": settings["site_tagline"]}
        if store.mock_sandbox_enabled:
            return sandbox.build_mock_announcements_payload(store)
        return {"ok": True, "announcements": store.get_announcements(),
                "site_tagline": store.get_setting("site_tagline", "")}

    @router.get("/__zy/admin/settings")
    async def admin_get_settings(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        data = routes.get_store().get_all_settings(mask_secrets=True)
        data["discord_guild_invite_url"] = ""
        data["computed_discord_redirect_uri"] = deps.redirect_uri(request)
        data["recommended_discord_redirect_uris"] = deps.recommended_redirect_uris(request)
        return data

    @router.post("/__zy/admin/discord/verify-config")
    async def admin_verify_discord_config(request: Request) -> Any:
        """Probe Discord OAuth2 endpoint to verify Client ID & Client Secret pair (catches Public Key mix-ups)."""
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"ok": False, "message": "HTTP 客户端尚未就绪"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        store = routes.get_store()
        cid = str((body or {}).get("discord_client_id") or store.get_setting("discord_client_id", "")).strip()
        raw_sec = str((body or {}).get("discord_client_secret") or "").strip()
        csec = (
            store.get_setting("discord_client_secret", "").strip()
            if (not raw_sec or raw_sec.startswith("***"))
            else raw_sec
        )
        if not cid or not csec:
            return routes.JSONResponse(
                {"ok": False, "message": "请先填写 Discord Client ID 与 Client Secret。"},
                status_code=400,
            )
        try:
            r = await client.post(
                f"{routes.discord_auth.DISCORD_API_BASE}/oauth2/token",
                data={
                    "client_id": cid,
                    "client_secret": csec,
                    "grant_type": "authorization_code",
                    "code": "yunma_kitchen_config_probe",
                    "redirect_uri": deps.redirect_uri(request),
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=10.0,
            )
        except Exception as exc:
            return routes.JSONResponse(
                {"ok": False, "message": f"无法连接 Discord 官方接口（请检查服务器网络/出口）: {exc}"},
                status_code=502,
            )
        err_code = ""
        try:
            err_code = str((r.json() or {}).get("error") or "")
        except Exception:
            pass
        if r.status_code == 401 or err_code == "invalid_client":
            return routes.JSONResponse(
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
            "recommended_redirect_uris": deps.recommended_redirect_uris(request),
        }

    @router.post("/__zy/admin/settings")
    async def admin_set_settings(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        try:
            body = await request.json()
        except ValueError:
            return routes.JSONResponse({"detail": "请求必须为 JSON 对象"}, status_code=400)
        store = routes.get_store()
        if not isinstance(body, dict) or any(k.startswith("admin_") for k in body):
            return routes.JSONResponse({"error": "use admin auth endpoints"}, status_code=400)
        if "discord_primary_roles_json" in body:
            return routes.JSONResponse({"error": "use primary-roles"}, status_code=400)
        if "cluster_primary_node" in body and body.pop("cluster_primary_node") != store.peer.designated_primary():
            return routes.JSONResponse({"error": "use cluster/primary"}, status_code=400)
        try:
            if "site_announcements_json" in body and not body.get("site_announcement"):
                body["site_announcement"] = ""
            _validate_site_settings(store, body)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        for locked in ("lottery_mode_enabled", "lottery_weight_alpha", "lottery_pity_multiplier",
                       "lottery_penalty_factor"):
            body.pop(locked, None)
        store.set_settings(body)
        store.peer.schedule_notify()
        return {"ok": True}
