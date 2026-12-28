from __future__ import annotations

import json
import re
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from .. import admin_auth, routes
from ..request_origin import _origin_key
from .context import RouteContext
from .portal import layout_response
from ..identity import avatar_response, identity, member_token, resolve
from .._db.panels import direct, lottery_action, panel
from .._db.lottery import evenly_spaced_window_times
from .._db.users_keys import RoleGateConflict
from .._db.admin_settings import normalize_gate_rules

ROLE_SETTINGS = {"discord_role_gate_json", "discord_primary_roles_json",
                 "discord_required_role_ids", "discord_blocked_role_ids"}


def _normalize_lottery_schedule(updates):
    count = updates.pop("lottery_daily_window_count", None)
    key = "lottery_window_times_bjt"
    if count is not None:
        updates[key] = evenly_spaced_window_times(count)
    elif key in updates:
        value = updates[key]
        parts = value if isinstance(value, list) else re.split(r"[,，\n]", str(value))
        times = [str(part).strip() for part in parts]
        if (not 1 <= len(times) <= 8 or len(set(times)) != len(times)
                or not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in times)):
            raise ValueError("请填写 1 至 8 个不重复的北京时间 HH:MM")
        updates[key] = ",".join(sorted(times))


def _validate_site_settings(store, updates: dict[str, Any]) -> list[dict[str, Any]] | None:
    for key, limit in (("gate_subtitle", 120), ("gate_login_btn_text", 40), ("gate_foot_hint", 80)):
        if key in updates:
            value = updates[key]
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError(f"{key} 必须为不超过 {limit} 字的文本")
            updates[key] = value.strip()
    if "gate_rules_json" in updates:
        updates["gate_rules_json"] = normalize_gate_rules(updates["gate_rules_json"])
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


async def _peer_supports_purge(peer):
    if not peer.enabled:
        return True
    now = time.time()
    max_age = max(60, peer.config.interval * 3)

    def fresh(seen):
        return type(seen) in (int, float) and now - max_age <= seen <= now + max_age

    remote = peer.remote_telemetry
    if not isinstance(remote, dict) or not fresh(remote.get("captured_at")):
        try:
            remote = await peer.fetch_remote_telemetry()
        except (ValueError, OSError, routes.httpx.HTTPError, KeyError, RuntimeError, TypeError, AttributeError):
            return False
        if not isinstance(remote, dict) or not fresh(remote.get("captured_at", now)):
            return False
    capabilities = remote.get("capabilities")
    return isinstance(capabilities, list) and "v2.8.2_layout_purge" in capabilities


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # ==================================================================
    # 2. Unified Yunma-Kitchen Admin Console & APIs
    # ==================================================================

    @router.get("/admin/zy", response_class=routes.HTMLResponse)
    async def admin_zy_page(request: Request) -> Response:
        if not deps.is_admin_entry(request):
            return routes.JSONResponse({"error": "not found"}, status_code=404)
        if not deps.admin_cookie_ok(request):
            return admin_auth.session_denied(request, html=True)
        return routes.HTMLResponse(routes.ADMIN_ZY_HTML)

    @router.get("/__zy/admin/csrf")
    async def admin_csrf(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return {"csrf": deps.get_admin_csrf(request)}

    @router.get("/__zy/admin/layout-prefs")
    @router.put("/__zy/admin/layout-prefs")
    @router.post("/__zy/admin/layout-prefs/reset")
    async def admin_layout_prefs(request: Request) -> Response:
        if (deny := deps.require_admin_api(request)) is not None:
            deny.headers["Cache-Control"] = "private, no-store"
            return deny
        return await layout_response(request, surface="admin")

    def _pre_blacklist_public_uid(uid):
        # Locally generated UUIDs are already safe. Legacy peer keys may contain a Snowflake.
        return "bl_" + member_token(uid) if re.search(r"\d{15,22}", uid) else uid

    def _pre_blacklist_items():
        def masked(value):
            return re.sub(r"\d{15,22}", "***", value or "")

        items = []
        for row in routes.get_store().list_pre_blacklist():
            did = row["discord_id"]
            ref = member_token(did)
            uid = _pre_blacklist_public_uid(row["entry_uid"])
            name = masked(row["username_norm"])
            member = identity(dict(row, username=name), admin=True)
            items.append({
                "id": uid, "entry_uid": uid,
                "username_norm": name, "handle": f"@{name}" if name else ref,
                "id_locked": True, "member_ref": ref,
                "display_name": masked(member["display_name"]), "reason": masked(row["reason"]),
                "hit_count": row["hit_count"], "last_hit_at": row["last_hit_at"],
                "locked_at": row["locked_at"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            })
        return items

    @router.get("/__zy/admin/pre-blacklist")
    async def admin_pre_blacklist(request: Request):
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        return {"ok": True, "items": _pre_blacklist_items()}

    @router.post("/__zy/admin/pre-blacklist")
    async def admin_add_pre_blacklist(request: Request):
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求必须为 JSON 对象")
            store = routes.get_store()
            result = store.add_pre_blacklist_entries(body.get("targets"), body.get("reason", ""))
            added = int(result.get("added", 0))
            updated = int(result.get("updated", result.get("merged", 0)))
            evicted = int(result.get("evicted", 0))
            total = added + updated
            items = _pre_blacklist_items()
            msg = f"已处理 {total} 条规则（新增 {added}，更新 {updated}，即时清退 {evicted} 人）"
            return {
                "ok": True,
                "added": added,
                "updated": updated,
                "evicted": evicted,
                "total_processed": total,
                "items": items,
                "message": msg,
            }
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.delete("/__zy/admin/pre-blacklist/{entry_id}")
    async def admin_delete_pre_blacklist(request: Request, entry_id: str):
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        store = routes.get_store()
        uid = entry_id
        if entry_id.startswith("bl_m_"):
            uid = next((row["entry_uid"] for row in store.list_pre_blacklist()
                        if _pre_blacklist_public_uid(row["entry_uid"]) == entry_id), None)
        if not uid or not store.remove_pre_blacklist_entry(uid):
            return routes.JSONResponse({"detail": "未找到预设禁入记录"}, status_code=404)
        return {"ok": True, "deleted": True, "entry_uid": _pre_blacklist_public_uid(uid), "message": "已移除预设禁入规则"}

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

        try:
            body = await request.json() if not navigate and await request.body() else {}
            page = body.get("target_page", request.query_params.get("target_page", "lottery"))
            if page not in routes.discord_auth.PORTAL_PAGES:
                raise ValueError()
        except (ValueError, AttributeError, RecursionError):
            return admin_auth.failure("无效的门户页面", 400)
        auth = request.app.state.admin_auth
        if getattr(request.state, "public_state4_ok", False):
            target = "/portal#" + page
            if navigate:
                return routes.RedirectResponse(target, 302, headers=admin_auth.BRIDGE_HEADERS)
            return routes.JSONResponse({"ok": True, "bridge_url": target}, headers=admin_auth.BRIDGE_HEADERS)
        parent, _, public, admin_origin = auth.domains(request)
        if not parent or auth.origin(request) != admin_origin:
            return admin_auth.missing()
        lease = request.state.admin_lease
        state = await admin_auth.auth_state(routes.get_store())
        did = state["admin_discord_id"].strip()
        if not did:
            return routes.JSONResponse({"detail": "尚未绑定管理员 Discord ID"}, status_code=400)
        if lease["admin_ver"] != int(state["admin_sessions_ver"]) or lease["discord_id"] not in ("", did):
            return admin_auth.locked()
        origin = "" if parent in admin_auth.LOOPBACK else public
        ticket = routes.discord_auth.issue_portal_bridge_ticket(did, direction="admin_to_portal",
                                                                lease=lease, target=page)
        target = f"{origin}/auth/portal-bridge?ticket={routes.quote(ticket)}"
        headers = admin_auth.BRIDGE_HEADERS
        if navigate:
            return routes.RedirectResponse(url=target, status_code=302, headers=headers)
        return routes.JSONResponse({"ok": True, "bridge_url": target, "expires_in": 30}, headers=headers)

    @router.get("/__zy/admin/overview")
    async def admin_overview(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        store = routes.get_store()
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
        local = await routes.asyncio.to_thread(routes.vps_monitor.local_telemetry, store, sample=True)
        matrix = await deps.fetch_upstream_matrix(sync_caps=True)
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
                "summary": store.get_dashboard_summary(),
                "peer_sync": peer.status(), "matrix": matrix}

    @router.post("/__zy/admin/cluster/primary")
    async def admin_cluster_primary(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        peer = routes.get_store().peer
        try:
            body = await request.json()
            target = str(body.get("node_id") or "").strip() if isinstance(body, dict) else ""
            status = await peer.switch_primary(target, confirm_old_primary_halted=body.get("confirm_old_primary_halted") is True)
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

    @router.get("/__zy/admin/avatar/{avatar_token}")
    async def admin_avatar(request: Request, avatar_token: str):
        if deny := deps.require_admin_api(request):
            return deny
        return await avatar_response(routes.get_store(), deps.get_http_client(), avatar_token)

    @router.get("/__zy/admin/keys-overview")
    async def admin_keys_overview(request: Request, state: str = "all", role_id: str = "", q: str = "",
                                  ticket_filter: str = "all", debuff_filter: str = "all", page: int = 1, page_size: int = 100):
        if deny := deps.require_admin_api(request):
            return deny
        if (state not in ("all", "normal", "risk", "banned", "expired", "frozen")
                or ticket_filter not in ("all", "active_ticket", "won_today", "no_ticket")
                or debuff_filter not in ("all", "0", "1_2", "3_plus")):
            return routes.JSONResponse({"detail": "未知的用户状态"}, status_code=400)
        store = routes.get_store()
        return store.keys_overview(state, role_id, q, ticket_filter, debuff_filter, page, page_size)

    @router.get("/__zy/admin/primary-roles")
    async def admin_get_roles(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        return routes.get_store().role_gate()

    def parse_gate(store, body, *, preview=False):
        fields = {"roles", "min_ranked_priority", "require_gate", "expected_version", "allow_open_gate"}
        if not preview:
            fields.add("evict_non_compliant")
        if not isinstance(body, dict) or "roles" not in body or body.keys() - fields:
            raise ValueError("请提供 roles 数组及门禁配置")
        if body.get("min_ranked_priority") is not None and type(body["min_ranked_priority"]) is not int:
            raise ValueError("min_ranked_priority 必须为整数或 null")
        if "expected_version" in body and type(body["expected_version"]) is not int:
            raise ValueError("expected_version 必须为整数")
        for key in ("require_gate", "evict_non_compliant", "allow_open_gate"):
            if key in body and type(body[key]) is not bool:
                raise ValueError(f"{key} 必须为布尔值")
        return {**body, "roles": store.normalize_primary_roles(body["roles"])}

    @router.post("/__zy/admin/primary-roles/preview-eviction")
    async def preview_eviction(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        store = routes.get_store()
        try:
            changes = parse_gate(store, await request.json(), preview=True)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        return {"ok": True, **store.preview_role_gate(changes)}

    async def save_and_enforce(store, changes, evict):
        try:
            gate, members = store.save_role_gate(changes, evict=evict)
        except RoleGateConflict as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=409)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        result = {"ok": True, **gate}
        if not evict:
            return result
        client = deps.get_http_client()
        sem = routes.asyncio.Semaphore(6)

        async def review(row):
            async with sem:
                if client is None:
                    return "deferred_transient_count" if row["has_token"] else "deferred_unverified_count"
                try:
                    rev = await routes.discord_auth.reverify_discord_user(
                        client=client, store=store, discord_id=row["discord_id"], force=True,
                        expected_gate_ver=gate["version"], expected_session_ver=row["session_ver"],
                        expected_activated_at=row["activated_at"])
                except Exception:
                    # One failed Discord request must not abort the remaining reviews.
                    return "deferred_transient_count"
                if rev.reason_code == "no_oauth_token":
                    return "deferred_unverified_count"
                if rev.skipped or rev.reason_code in ("user_not_found", "account_banned"):
                    return "deferred_stale_count"
                if rev.ok and rev.active:
                    return "kept_compliant"
                if rev.ok and not rev.active and rev.reason_code in routes.discord_auth.EVICTION_REASONS:
                    return "evicted_count"
                return "deferred_transient_count"

        outcomes = await routes.asyncio.gather(*(review(row) for row in members))
        result["total_active_users"] = len(members)
        for key in ("kept_compliant", "evicted_count", "deferred_transient_count",
                    "deferred_unverified_count", "deferred_stale_count"):
            result[key] = outcomes.count(key)
        return result

    @router.put("/__zy/admin/primary-roles")
    async def admin_put_roles(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        store = routes.get_store()
        try:
            changes = parse_gate(store, await request.json())
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        evict = changes.pop("evict_non_compliant", False)
        return await save_and_enforce(store, changes, evict)

    @router.post("/__zy/admin/primary-roles/enforce-eviction")
    async def enforce_eviction(request: Request):
        if deny := deps.require_admin_api(request):
            return deny
        try:
            body = await request.json() if await request.body() else {}
            if body != {} and (not isinstance(body, dict) or set(body) != {"evict_non_compliant"}
                               or body["evict_non_compliant"] is not True):
                raise ValueError("请确认执行当前门禁规则")
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        return await save_and_enforce(routes.get_store(), {}, True)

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

    # Beijing rolling lottery and appeals

    @router.get("/__zy/admin/lottery/overview")
    async def admin_lottery_overview(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        await deps.fetch_upstream_matrix()
        return store.get_admin_lottery_activity()

    @router.post("/__zy/admin/lottery/config")
    async def admin_set_lottery_config(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        if not isinstance(body, dict):
            return routes.JSONResponse({"detail": "请求必须为 JSON 对象"}, status_code=400)
        updates = {}
        for name in ("daily_window_count", "window_times_bjt", "window_minutes", "pool_safety_ratio"):
            setting = f"lottery_{name}"
            for key in (name, setting):
                if key in (body or {}) and body[key] is not None:
                    updates[setting] = body[key]
        store = routes.get_store()
        try:
            _normalize_lottery_schedule(updates)
            if updates:
                store.set_settings(updates)
                store.peer.schedule_notify()
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        return {"ok": True, "config": store.get_lottery_config(), "activity": store.get_admin_lottery_activity()}

    @router.post("/__zy/admin/lottery/windows/{window_idx}/action")
    async def admin_window_action(request: Request, window_idx: int) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("无效的窗口操作")
            if body.get("action") == "settle_now":
                await deps.fetch_upstream_matrix(sync_caps=True)
                await routes.get_store().peer.pull(force=True, before_draw=True)
            return routes.get_store().admin_window_action(
                window_idx, str(body.get("action", "")), int(body.get("duration_minutes", 30)),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/bonus-window")
    async def admin_lottery_bonus_window(request: Request) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        body = await request.json() if (await request.body()) else {}
        mins = int((body or {}).get("duration_minutes") or 30)
        label = str((body or {}).get("label") or "临时加开").strip()
        try:
            await deps.fetch_upstream_matrix(sync_caps=True)
            res = routes.get_store().admin_open_bonus_window(duration_minutes=mins, label=label)
            return res
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/settle-now")
    async def admin_lottery_settle_now(request: Request) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        try:
            await deps.fetch_upstream_matrix(sync_caps=True)
            await routes.get_store().peer.pull(force=True, before_draw=True)
            return routes.get_store().admin_force_settle_open_window()
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/lottery/grant-direct")
    async def admin_lottery_grant_direct(request: Request) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        store = routes.get_store()
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求必须为 JSON 对象")
            did = resolve(store, body.get("target") or body.get("member_ref") or body.get("discord_id"))
            bid = str(body.get("bucket_id") or "").strip()
            if not bid:
                raise ValueError("缺少 bucket_id")
            quota = int(body.get("quota") or 10)
            ts = time.time()
            mode = body.get("expire_mode")
            minutes = body.get("duration_minutes")
            deadline = float(body.get("expires_at") or 0)
            if deadline and not ts < deadline <= ts + 10080 * 60:
                raise ValueError("到期时间必须在未来七天内")
            if mode == "custom" or (mode is None and minutes not in (None, "") and int(minutes) > 0):
                if minutes not in (None, "") or not deadline:
                    if not 1 <= int(minutes or 0) <= 10080:
                        raise ValueError("有效期必须为 1 至 10080 分钟")
                    deadline = deadline or ts + int(minutes) * 60.0
                mode = "custom"
            res = store.grant_direct_ticket(
                did, bid, quota, expires_at=deadline, expire_mode=mode, duration_minutes=minutes, now=ts,
            )
        except (TypeError, ValueError, OverflowError) as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        store.peer.schedule_notify()
        member = identity(store.get_discord_user(did) or {"discord_id": did}, admin=True)
        grant_out = {**res, **member}
        grant_out.pop("discord_id", None)
        return {"ok": True, "grant": grant_out, **member}

    @router.get("/__zy/admin/appeals")
    async def admin_list_appeals(request: Request, status: str = "pending", appeal_type: str = "",
                                 q: str = "", page: int = 1, page_size: int = 100) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        return panel(store, "appeals", page, page_size, q, status, appeal_type=appeal_type)

    @router.get("/__zy/admin/lottery/items")
    async def lottery_items(request: Request, kind: str = "grants", bucket_id: str = "", status: str = "",
                            source: str = "", q: str = "", page: int = 1, page_size: int = 100):
        if deny := deps.require_admin_api(request):
            return deny
        if kind not in ("applications", "grants") or source not in ("", "lottery", "manual"):
            return routes.JSONResponse({"detail": "筛选条件无效"}, status_code=400)
        return panel(routes.get_store(), kind, page, page_size, q, status, bucket_id, source)

    @router.get("/__zy/admin/security/penalties")
    async def penalties(request: Request, filter: str = "all", q: str = "", page: int = 1, page_size: int = 100):
        if deny := deps.require_admin_api(request):
            return deny
        if filter not in ("all", "frozen", "has_debuff", "has_code_strike", "banned"):
            return routes.JSONResponse({"detail": "筛选条件无效"}, status_code=400)
        return panel(routes.get_store(), "penalties", page, page_size, q, risk=filter)

    @router.post("/__zy/admin/appeals/batch")
    @router.post("/__zy/admin/lottery/batch")
    async def review_batch(request: Request, body: dict):
        if deny := deps.require_admin_api(request):
            return deny
        appeals = request.url.path.endswith("/appeals/batch")
        ids = body.get("appeal_ids" if appeals else "ids")
        decision = body.get("decision")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 200 or
                (appeals and decision not in ("approve", "reject")) or
                (not appeals and body.get("action") not in ("revoke_grants", "cancel_applications", "compensate_direct"))):
            return routes.JSONResponse({"detail": "批量操作参数无效"}, status_code=400)
        store = routes.get_store()
        results = []
        for raw in ids:
            result = {"id": raw, "ok": False, "skipped": False}
            try:
                if isinstance(raw, bool) or not str(raw).isdecimal():
                    raise ValueError("记录编号无效")
                if appeals:
                    store.resolve_penalty_appeal(int(raw), decision="clear" if decision == "approve" else "reject",
                                                 admin_reply=str(body.get("admin_note") or ""))
                elif not lottery_action(store, body, int(raw)):
                    result["skipped"] = True
                result["ok"] = not result["skipped"]
            except (TypeError, ValueError, KeyError, OverflowError) as exc:
                result.update(message=str(exc), skipped="已处理" in str(exc))
            results.append(result)
        succeeded = sum(r["ok"] for r in results)
        skipped = sum(r["skipped"] for r in results)
        if succeeded:
            store.peer.schedule_notify()
        return dict(ok=True, succeeded=succeeded, skipped=skipped, failed=len(ids)-succeeded-skipped, results=results)

    @router.post("/__zy/admin/appeals/{appeal_id}/resolve")
    async def admin_resolve_appeal(request: Request, appeal_id: int) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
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

    @router.post("/__zy/admin/security/penalties/batch")
    @router.post("/__zy/admin/discord-users/batch")
    async def admin_batch_users(request: Request) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        try:
            body = await request.json()
        except ValueError:
            body = None
        raw = (body.get("targets") or body.get("discord_ids")) if isinstance(body, dict) else None
        store = routes.get_store()
        action = body.get("action") if isinstance(body, dict) else None
        if request.url.path.endswith("/penalties/batch") and action not in (
                "sub_debuff", "clear_debuff", "add_debuff", "clear_code_strikes", "unfreeze", "unban"):
            return routes.JSONResponse({"detail": "未知的批量操作"}, status_code=400)
        if action == "purge_member":
            if not admin_auth.methods(store.admin_state()):
                return routes.JSONResponse({
                    "detail": "彻底删除成员档案需先在「个人 ▸ 2FA 与设备安全」中启用 TOTP 或 Passkey 二次验证",
                    "code": "mfa_setup_required"}, status_code=403)
            if (step_deny := deps.require_stepup(request)) is not None:
                return step_deny
            if not await _peer_supports_purge(store.peer):
                return routes.JSONResponse({
                    "detail": "集群对端节点尚未完成 V2.8.2 升级同步，请待双机版本对齐后再执行彻底删档",
                    "code": "peer_upgrade_pending"}, status_code=409)
            if not isinstance(raw, list) or any(
                    not isinstance(ref, str) or not re.fullmatch(r"m_[0-9a-f]{12}|[0-9]{15,22}", ref) for ref in raw):
                return routes.JSONResponse({"detail": "彻底删除操作仅接受稳定成员标识"}, status_code=400)
        if not isinstance(raw, list) or not raw or any(
            not isinstance(did, str) or not did.strip() for did in raw
        ):
            return routes.JSONResponse({"detail": "请选择成员"}, status_code=400)
        ids = list(dict.fromkeys(did.strip() for did in raw))
        if len(ids) > 200:
            return routes.JSONResponse({"detail": "每次最多操作 200 名成员"}, status_code=400)
        try:
            ids = list(dict.fromkeys(resolve(store, target) for target in ids))
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        reason = str(body.get("reason") or "管理员调整")
        if action == "purge_member" and store.get_setting("admin_discord_id", "").strip() in ids:
            return routes.JSONResponse({"detail": "不能彻底删除当前站点管理员账号"}, status_code=400)
        patches = {
            "add_debuff": {"delta_stacks": 1, "reason": reason},
            "sub_debuff": {"delta_stacks": -1, "reason": reason},
            "clear_debuff": {"clear_penalties": True, "reason": reason},
            "clear_code_strikes": {"clear_code_strikes": True},
            "unfreeze": {"application_frozen": False, "reason": reason},
            "clear_risk": {"clear_risk": True},
            "clear_penalties": {"clear_penalties": True},
            "ban": {"is_banned": True, "ban_reason": str(body.get("ban_reason") or "").strip() or "管理员批量封禁"},
            "unban": {"is_banned": False, "ban_reason": ""},
            "clear_ua_flags": {"clear_ua_flags": True},
        }
        if action not in (*patches, "reset_key", "reverify", "kick_delete", "grant_direct", "purge_member"):
            return routes.JSONResponse({"detail": "未知的批量操作"}, status_code=400)
        client = deps.get_http_client()
        if action == "reverify" and client is None:
            return routes.JSONResponse({"detail": "HTTP 客户端尚未就绪"}, status_code=503)

        sem = routes.asyncio.Semaphore(6)

        async def apply_one(did):
            async with sem:
                target = {"purge_ref": member_token(did)} if action == "purge_member" else {"discord_id": did}
                try:
                    if action == "reverify":
                        rev = await routes.discord_auth.reverify_discord_user(
                            client=client, store=store, discord_id=did, force=True)
                        return {"discord_id": did, "ok": bool(rev.ok), "active": rev.active,
                                "reason_code": rev.reason_code, "message": rev.message}
                    if action == "grant_direct":
                        changed = await routes.asyncio.to_thread(direct, store, did, body)
                    elif action == "kick_delete":
                        changed = await routes.asyncio.to_thread(store.kick_delete, did)
                    elif action == "purge_member":
                        changed = await routes.asyncio.to_thread(store.purge_member, did)
                    elif action == "reset_key":
                        changed = await routes.asyncio.to_thread(store.rotate_discord_key, did)
                    else:
                        changed = await routes.asyncio.to_thread(store.update_discord_user, did, patches[action])
                    return {**target, "ok": bool(changed),
                            "message": "操作成功" if changed else "成员或密钥不存在"}
                except Exception:
                    return {**target, "ok": False, "message": "操作失败"}

        results = await routes.asyncio.gather(*(apply_one(did) for did in ids))
        total = len(ids)
        count = sum(item["ok"] for item in results)
        if count:
            store.peer.schedule_notify()
        return {"ok": True, "action": action, "processed": total, "succeeded": count,
                "failed": total-count, "results": results, "message": f"已完成 {count}/{total} 名成员的操作"}

    @router.patch("/__zy/admin/discord-users/{discord_id}")
    async def admin_patch_discord_user(request: Request, discord_id: str) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        store = routes.get_store()
        try:
            discord_id = resolve(store, discord_id)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        body = await request.json()
        updated = store.update_discord_user(discord_id, body or {})
        if not updated:
            return routes.JSONResponse({"detail": "用户不存在"}, status_code=404)
        store.peer.schedule_notify()
        return {"ok": True, "user": updated}

    @router.post("/__zy/admin/discord-users/{discord_id}/reverify")
    async def admin_reverify_discord_user(request: Request, discord_id: str) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        store = routes.get_store()
        try:
            discord_id = resolve(store, discord_id)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "HTTP 客户端尚未就绪"}, status_code=503)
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
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
        store = routes.get_store()
        try:
            discord_id = resolve(store, discord_id)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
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
            patch = {"delta_stacks": 1, "reason": reason}
        elif action == "freeze_apply":
            patch = {"application_frozen": True, "freeze_reason": reason or "管理员手动关闭申请窗口"}
        elif action == "unfreeze_apply":
            cur_u = store.get_discord_user(discord_id)
            new_st = min(2, int((cur_u or {}).get("penalty_stacks", 0)))
            patch = {"penalty_stacks": new_st, "application_frozen": False, "freeze_reason": ""}
        else:
            return routes.JSONResponse({"detail": f"不支持的操作: {action}"}, status_code=400)
        updated = store.update_discord_user(discord_id, patch)
        if not updated:
            return routes.JSONResponse({"detail": "用户不存在"}, status_code=404)
        store.peer.schedule_notify()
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
        items = store.query_logs(limit=limit, pt_date=pt_date, **filters)
        return {"ok": True, "items": items, **store.get_logs_daily_summary(**filters)}

    @router.delete("/__zy/admin/logs")
    @router.post("/__zy/admin/logs/clear")
    async def admin_clear_logs(request: Request) -> Any:
        if (deny := deps.require_admin_api(request)) is not None:
            return deny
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
            settings = store.set_settings(updates)
            store.peer.schedule_notify()
            return {"ok": True, "announcements": announcements, "site_tagline": settings["site_tagline"]}
        return {"ok": True, "announcements": store.get_announcements(),
                "site_tagline": store.get_setting("site_tagline", "")}

    @router.get("/__zy/admin/settings")
    async def admin_get_settings(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        data = store.get_all_settings(mask_secrets=True)
        data["pool_min_bm"] = store.pool_min_benchmarks()
        for key in ROLE_SETTINGS:
            data.pop(key, None)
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
                f"{routes.discord_auth.get_discord_api_base()}/oauth2/token",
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
        if ROLE_SETTINGS.intersection(body):
            return routes.JSONResponse({"error": "use primary-roles"}, status_code=400)
        if "cluster_primary_node" in body and body.pop("cluster_primary_node") != store.peer.designated_primary():
            return routes.JSONResponse({"error": "use cluster/primary"}, status_code=400)
        try:
            if "site_announcements_json" in body and not body.get("site_announcement"):
                body["site_announcement"] = ""
            _validate_site_settings(store, body)
            _normalize_lottery_schedule(body)
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        for locked in ("lottery_mode_enabled", "lottery_weight_alpha", "lottery_pity_multiplier",
                       "lottery_penalty_factor"):
            body.pop(locked, None)
        try:
            store.set_settings(body)
            if "lottery_window_times_bjt" in body or "lottery_window_minutes" in body:
                store.tick_lottery_and_audits()
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)
        store.peer.schedule_notify()
        return {"ok": True}
