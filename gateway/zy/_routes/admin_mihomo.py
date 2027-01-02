from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from .. import routes
from .context import RouteContext


def register_routes(router: APIRouter, deps: RouteContext) -> None:
    # Publish the startup block before the gateway accepts requests or starts its ticker.
    routes.mihomo_mgr.sticky_state(routes.get_store())

    @router.get("/__zy/admin/mihomo/services")
    async def admin_services(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return {"ok": True, "services": routes.mihomo_mgr.get_flclash_services_status()}

    @router.post("/__zy/admin/mihomo/services/probe")
    async def admin_probe_services(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            body = await request.json() if await request.body() else {}
            if not isinstance(body, dict):
                raise ValueError("无效的探测参数")
            services = await routes.mihomo_mgr.probe_flclash_services(client, targets=body.get("targets"))
            return {"ok": True, "services": services}
        except ValueError as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/__zy/admin/mihomo/status")
    async def admin_mihomo_status(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        store = routes.get_store()
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({
                "detail": "client not ready",
                "sticky_policy": routes.mihomo_mgr.build_sticky_policy_snapshot({}, store),
                "egress_gate": routes.mihomo_mgr.egress_gate_snapshot(store),
            }, status_code=503)
        saved_url = store.get_setting("mihomo_subscription_url", "").strip()
        st = await routes.mihomo_mgr.get_mihomo_status(client, legacy_url_hint=saved_url, store=store)
        if "egress_gate" not in st:
            st["egress_gate"] = routes.mihomo_mgr.egress_gate_snapshot(
                store, primary_group=st.get("primary_group") or "",
            )
        st["has_saved_url"] = bool(saved_url or (st.get("profiles", {}).get("count", 0) > 0))
        return st

    @router.post("/__zy/admin/mihomo/sticky-policy")
    async def admin_mihomo_sticky_policy(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return routes.JSONResponse({"detail": "无效的策略参数"}, status_code=400)
        region = body.get("region_keywords", "")
        sticky_node = body.get("sticky_node", "")
        if not isinstance(region, str) or not isinstance(sticky_node, str):
            return routes.JSONResponse({"detail": "地区关键词和节点名称必须是字符串"}, status_code=400)
        updates = {}
        if region.strip():
            updates["mihomo_region_allow_keywords"] = region.strip()
        if "auto_failover" in body:
            auto = body["auto_failover"]
            if auto not in (0, 1, "0", "1"):
                return routes.JSONResponse({"detail": "auto_failover 必须为布尔值或 0/1"}, status_code=400)
            updates["mihomo_auto_failover"] = str(int(auto))

        store = routes.get_store()
        mgr = routes.mihomo_mgr
        sticky_node = sticky_node.strip()
        switched = False
        if updates or sticky_node:
            state = mgr.sticky_state(store)
            async with state.lock:
                previous = mgr._region_keywords(store)
                keywords = updates.get("mihomo_region_allow_keywords", previous)
                if sticky_node:
                    from .._mihomo.failover import taiwan_node
                    if not taiwan_node(sticky_node, keywords):
                        return routes.JSONResponse({"ok": False, "detail": "仅允许选择台湾白名单节点"}, status_code=400)
                if keywords != previous:
                    state.policy_revision += 1
                    state.set_egress_block("台湾出口授权策略已变更", "policy_changed")
                    store.set_settings({"mihomo_region_allow_keywords": keywords})
                    state.last_check = float("-inf")
                if sticky_node:
                    ok, message = await mgr.select_locked(
                        client, state, sticky_node, None, keywords, strict=False, check_policy=True,
                    )
                    if not ok:
                        return routes.JSONResponse({"ok": False, "detail": message}, status_code=400)
                    updates["mihomo_selected_node"] = sticky_node
                    switched = True
                store.set_settings(updates)
                state.streak = 0
                if sticky_node:
                    store.peer.schedule_mihomo_action({
                        "op": "select", "name": sticky_node, "group": None, "flush": True,
                    })
        if body.get("trigger_failover") is True:
            result = await mgr.evaluate_sticky_failover(
                client, store, force_failover=True, reason="管理员手动触发容灾择优",
            )
            if result.get("ok") is False:
                return routes.JSONResponse(result, status_code=502)
            switched = switched or bool(result.get("switched"))
        status = await mgr.get_mihomo_status(
            client, legacy_url_hint=store.get_setting("mihomo_subscription_url", "").strip(), store=store,
        )
        return {"ok": True, "switched": switched, "sticky_policy": status["sticky_policy"]}

    @router.post("/__zy/admin/mihomo/mode")
    async def admin_mihomo_set_mode(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        mode = str((body or {}).get("mode") or "").strip().lower()
        ok, msg = await routes.mihomo_mgr.set_outbound_mode(client, mode)
        return routes.JSONResponse({"ok": ok, "mode": mode, "message": msg}, status_code=200 if ok else 400)

    @router.get("/__zy/admin/mihomo/profiles")
    async def admin_mihomo_list_profiles(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        return {"ok": True, **routes.mihomo_mgr.list_profiles(legacy_url_hint=saved_url)}

    @router.post("/__zy/admin/mihomo/profiles/url")
    async def admin_mihomo_save_url_profile(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        url = str((body or {}).get("url") or "").strip()
        name = str((body or {}).get("name") or "").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        auto_min = int((body or {}).get("auto_update_minutes", 720) or 0)
        activate = bool((body or {}).get("activate", True))
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            res = await routes.mihomo_mgr.save_url_profile(
                client,
                url,
                name=name,
                profile_id=pid,
                auto_update_minutes=auto_min,
                activate=activate,
                legacy_url_hint=saved_url,
            )
            if url.startswith(("http://", "https://")) and "..." not in url:
                routes.get_store().set_settings({"mihomo_subscription_url": url})
            return res
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/profiles/yaml")
    async def admin_mihomo_save_yaml_profile(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        yaml_text = str((body or {}).get("yaml") or "").strip()
        name = str((body or {}).get("name") or (body or {}).get("title") or "FlClash 本地配置").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        activate = bool((body or {}).get("activate", True))
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await routes.mihomo_mgr.save_yaml_profile(
                client,
                yaml_text,
                name=name,
                profile_id=pid,
                activate=activate,
                legacy_url_hint=saved_url,
            )
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/profiles/refresh-all")
    async def admin_mihomo_refresh_all_profiles(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        return await routes.mihomo_mgr.refresh_all_profiles(client, legacy_url_hint=saved_url)

    @router.post("/__zy/admin/mihomo/profiles/{profile_id}/activate")
    async def admin_mihomo_activate_profile(request: Request, profile_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await routes.mihomo_mgr.activate_profile(client, profile_id, legacy_url_hint=saved_url)
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/profiles/{profile_id}/refresh")
    async def admin_mihomo_refresh_single_profile(request: Request, profile_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await routes.mihomo_mgr.refresh_profile(client, profile_id, legacy_url_hint=saved_url)
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.patch("/__zy/admin/mihomo/profiles/{profile_id}")
    async def admin_mihomo_patch_profile(request: Request, profile_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        body = await request.json()
        try:
            return await routes.mihomo_mgr.update_profile_metadata(
                profile_id,
                name=(body or {}).get("name"),
                url=(body or {}).get("url"),
                auto_update_minutes=(body or {}).get("auto_update_minutes"),
            )
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.get("/__zy/admin/mihomo/profiles/{profile_id}/yaml")
    async def admin_mihomo_get_profile_yaml(request: Request, profile_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return {"ok": True, **routes.mihomo_mgr.get_profile_raw_yaml(profile_id, legacy_url_hint=saved_url)}
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=404)

    @router.delete("/__zy/admin/mihomo/profiles/{profile_id}")
    async def admin_mihomo_delete_profile(request: Request, profile_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        try:
            result = await routes.mihomo_mgr.delete_profile(client, profile_id)
            if result.get("ok"):
                routes.get_store().peer.deleted_file(f"mihomo/profiles/{profile_id}.yaml")
            return result
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/override-rules")
    async def admin_mihomo_save_override_rules(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        raw_rules = (body or {}).get("rules")
        if isinstance(raw_rules, str):
            rules_list = [ln.strip() for ln in raw_rules.splitlines() if ln.strip()]
        elif isinstance(raw_rules, list):
            rules_list = [str(x).strip() for x in raw_rules if str(x).strip()]
        else:
            rules_list = []
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        try:
            return await routes.mihomo_mgr.update_override_rules_and_reload(
                client, rules_list, legacy_url_hint=saved_url
            )
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/subscribe")
    async def admin_mihomo_subscribe(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        url = str((body or {}).get("url") or "").strip()
        name = str((body or {}).get("name") or "").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        saved_url = routes.get_store().get_setting("mihomo_subscription_url", "").strip()
        if not url or url.startswith("***"):
            url = saved_url
        if not url:
            return routes.JSONResponse({"detail": "请先粘贴 FlClash 订阅链接"}, status_code=400)
        try:
            res = await routes.mihomo_mgr.save_url_profile(
                client, url, name=name, profile_id=pid, activate=True, legacy_url_hint=saved_url
            )
            if "..." not in url:
                routes.get_store().set_settings({"mihomo_subscription_url": url})
            return res
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/import-yaml")
    async def admin_mihomo_import_yaml(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        yaml_text = str((body or {}).get("yaml") or "").strip()
        title = str((body or {}).get("title") or (body or {}).get("name") or "FlClash 本地导入配置").strip()
        pid = str((body or {}).get("id") or "").strip() or None
        try:
            return await routes.mihomo_mgr.save_yaml_profile(
                client, yaml_text, name=title, profile_id=pid, activate=True
            )
        except Exception as exc:
            return routes.JSONResponse({"detail": str(exc)}, status_code=400)

    @router.post("/__zy/admin/mihomo/select")
    async def admin_mihomo_select(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json()
        name = str((body or {}).get("name") or "").strip()
        group = str((body or {}).get("group") or "").strip() or None
        store = routes.get_store()
        mgr = routes.mihomo_mgr
        state = mgr.sticky_state(store)
        async with state.lock:
            ok, msg = await mgr.select_locked(
                client, state, name, group, mgr._region_keywords(store), check_policy=True,
            )
            if ok:
                store.set_settings({"mihomo_selected_node": name})
                store.peer.schedule_mihomo_action({"op": "select", "name": name, "group": group, "flush": True})
        return routes.JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.get("/__zy/admin/mihomo/connections")
    async def admin_mihomo_connections(request: Request, search: str = "") -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        return await routes.mihomo_mgr.get_active_connections(client, search=search)

    @router.delete("/__zy/admin/mihomo/connections/{conn_id}")
    async def admin_mihomo_close_one_connection(request: Request, conn_id: str) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        ok, msg = await routes.mihomo_mgr.close_single_connection(client, conn_id)
        return routes.JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.post("/__zy/admin/mihomo/close-connections")
    async def admin_mihomo_close_connections(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        ok, msg = await routes.mihomo_mgr.close_all_connections(client)
        return routes.JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @router.post("/__zy/admin/mihomo/test-delay")
    async def admin_mihomo_test_delay(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        client = deps.get_http_client()
        if client is None:
            return routes.JSONResponse({"detail": "client not ready"}, status_code=503)
        body = await request.json() if (await request.body()) else {}
        target_nodes = (body or {}).get("nodes")
        group = str((body or {}).get("group") or "").strip() or None
        test_url = str((body or {}).get("test_url") or routes.mihomo_mgr.DEFAULT_TEST_URL).strip()
        try:
            timeout_ms = int((body or {}).get("timeout_ms", 2200))
        except (ValueError, TypeError, OverflowError):
            return routes.JSONResponse({"detail": "无效的测速超时"}, status_code=400)
        node_list = [str(x) for x in target_nodes if str(x).strip()] if isinstance(target_nodes, list) else None
        group_delays = {}
        delays = await routes.mihomo_mgr.test_nodes_delay(
            client,
            node_names=node_list,
            group_name=group,
            test_url=test_url,
            timeout_ms=timeout_ms,
            group_delays=group_delays,
        )
        if delays:
            routes.get_store().peer.schedule_mihomo_action({"op": "delays", "delays": delays})
        return {"ok": True, "delays": delays, "group_delays": group_delays, "tested_count": len(delays)}

    @router.get("/__zy/admin/mihomo/probe-targets")
    async def admin_mihomo_probe_targets(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return await routes.mihomo_mgr.probe_ai_targets()

    @router.get("/__zy/admin/mihomo/logs")
    async def admin_mihomo_logs(
        request: Request, level: str = "all", search: str = "", limit: int = 150
    ) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return routes.mihomo_mgr.get_mihomo_logs(level=level, search=search, limit=limit)

    @router.post("/__zy/admin/mihomo/logs/clear")
    async def admin_mihomo_clear_logs(request: Request) -> Any:
        deny = deps.require_admin_api(request)
        if deny is not None:
            return deny
        return routes.mihomo_mgr.clear_mihomo_logs()
