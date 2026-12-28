from __future__ import annotations

import re
import time
from typing import Any

from fastapi import APIRouter, Request

from .. import admin_auth, routes
from .._db.lottery import evenly_spaced_window_times
from .._db.panels import direct, lottery_action, panel
from ..identity import identity, member_token, resolve
from .context import RouteContext


def normalize_lottery_schedule(updates):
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


def register_pre_blacklist_routes(router: APIRouter, deps: RouteContext) -> None:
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


def register_lottery_and_appeal_routes(router: APIRouter, deps: RouteContext) -> None:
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
            normalize_lottery_schedule(updates)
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


def register_member_routes(router: APIRouter, deps: RouteContext) -> None:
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
