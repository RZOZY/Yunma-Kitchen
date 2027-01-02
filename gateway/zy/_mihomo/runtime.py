"""Mihomo controller operations, dashboard telemetry and service probes."""
from __future__ import annotations

from typing import Any

import httpx

from .. import db, mihomo_mgr as _mgr
from .failover import taiwan_node


async def _ordered_group_names(proxies: dict[str, Any], *, global_mode: bool = False) -> list[str]:
    config_names, *_ = await _mgr.asyncio.to_thread(_mgr._config_summary, _mgr.mihomo_config_path())
    names = [name for name in config_names if name in proxies]
    for name, info in proxies.items():
        if (isinstance(info, dict) and info.get("type") in _mgr._GROUP_TYPES
                and name != "GLOBAL" and name not in names):
            names.append(name)
    if global_mode and "GLOBAL" in proxies:
        names.insert(0, "GLOBAL")
    return names


def _primary_group_name(proxies: dict[str, Any], names: list[str]) -> str:
    for name in names:
        info = proxies[name]
        if info.get("type", "Selector") == "Selector" and not info.get("hidden"):
            return name
    return names[0] if names else ""


async def _live_primary_group(client: httpx.AsyncClient, proxies: dict[str, Any]) -> str:
    # Match the dashboard's GLOBAL selector only when global routing is active.
    global_mode = False
    if "GLOBAL" in proxies:
        cfg = await client.get(f"{_mgr.mihomo_controller_url()}/configs", headers=_mgr._mihomo_headers(), timeout=2.0)
        mode = str(cfg.json().get("mode")).lower() if cfg.status_code == 200 else ""
        if mode not in ("rule", "global"):
            raise ValueError("无法确认台湾出口路由模式")
        global_mode = mode == "global"
    names = await _mgr._ordered_group_names(proxies, global_mode=global_mode)
    return _mgr._primary_group_name(proxies, names)


def _resolve_leaf(proxies, name, delays, *, history=True):
    """Walk the selected chain and prefer the deepest available measurement."""
    seen = set()
    delay = 0
    while name and name not in seen:
        seen.add(name)
        info = proxies.get(name) or {}
        hist = info.get("history") if history else None
        value = int(hist[-1].get("delay") or 0) if hist and isinstance(hist[-1], dict) else 0
        delay = value if value > 0 else delays.get(name, delay)
        name_next = info.get("now")
        if not isinstance(name_next, str) or not name_next:
            break
        name = name_next
    return name, delay


async def get_mihomo_status(
    client: httpx.AsyncClient, *, legacy_url_hint: str = "", store: Any = None,
) -> dict[str, Any]:
    result = await _mgr._read_mihomo_status(client, legacy_url_hint=legacy_url_hint, store=store)
    result["sticky_policy"] = _mgr.build_sticky_policy_snapshot(result, store)
    if "egress_gate" not in result:
        result["egress_gate"] = _mgr.egress_gate_snapshot(store, primary_group=result.get("primary_group") or "")
    return result


async def _status_rules(client, base, headers):
    # Keep the optional request and decoding inside gather's exception isolation.
    reply = await client.get(f"{base}/rules", headers=headers, timeout=2.0)
    if reply.status_code == 200:
        return reply.json().get("rules")


async def _read_mihomo_status(client: httpx.AsyncClient, *, legacy_url_hint: str, store=None) -> dict[str, Any]:
    """Query live FlClash/Mihomo controller for mode, all proxy-groups, delays, profiles, and waveform telemetry."""
    base = _mgr.mihomo_controller_url()
    hdrs = _mgr._mihomo_headers()
    profs = await _mgr.asyncio.to_thread(_mgr.list_profiles, legacy_url_hint=legacy_url_hint)
    active_prof = next((p for p in profs["profiles"] if p.get("active")), None)
    sub_meta = (
        {
            "profile_id": active_prof["id"],
            "profile_title": active_prof["name"],
            "source": active_prof["type"],
            "updated_at": active_prof["updated_at"],
            **(active_prof.get("userinfo") or {}),
        }
        if active_prof
        else _mgr.load_subscription_meta()
    )

    result: dict[str, Any] = {
        "engine": "FlClash (Mihomo Meta)",
        "reachable": False,
        "version": "",
        "mode": "rule",
        "log_level": "info",
        "controller": base,
        "proxy_url": f"http://127.0.0.1:{_mgr.mihomo_proxy_port()}",
        "primary_group": "",
        "active_node": "",
        "auto_resolved_node": "",
        "fallback_resolved_node": "",
        "groups": [],
        "nodes": [],
        "subscription": _mgr._public_profile(sub_meta),
        "profiles": profs,
        "test_url_presets": _mgr.TEST_URL_PRESETS,
        "traffic": {
            "up_bps": int(_mgr._LAST_TRAFFIC_SAMPLE["up_bps"]),
            "down_bps": int(_mgr._LAST_TRAFFIC_SAMPLE["down_bps"]),
            "up_total": int(_mgr._LAST_TRAFFIC_SAMPLE["up_total"]),
            "down_total": int(_mgr._LAST_TRAFFIC_SAMPLE["down_total"]),
            "active_connections": 0,
            "memory_bytes": int(_mgr._LAST_TRAFFIC_SAMPLE["memory_bytes"]),
        },
        "speed_history": list(_mgr._SPEED_HISTORY),
        "config_exists": _mgr.mihomo_config_path().is_file(),
        "error": "",
    }
    try:
        r_prox, r_ver, r_conn, r_cfg, rules = await _mgr.asyncio.gather(
            client.get(f"{base}/proxies", headers=hdrs, timeout=2.5),
            client.get(f"{base}/version", headers=hdrs, timeout=2.0),
            client.get(f"{base}/connections", headers=hdrs, timeout=2.0),
            client.get(f"{base}/configs", headers=hdrs, timeout=2.0),
            _status_rules(client, base, hdrs),
            return_exceptions=True,
        )
        if isinstance(r_prox, Exception):
            result["error"] = str(r_prox)[:120]
            return result
        if r_prox.status_code != 200:
            result["error"] = f"FlClash 内核返回 HTTP {r_prox.status_code}"
            return result

        result["reachable"] = True
        if not isinstance(r_ver, Exception) and r_ver.status_code == 200:
            version = str((r_ver.json() or {}).get("version") or "").strip()
            result["version"] = "v" + version.lstrip("vV") if version.startswith(("v", "V")) else version

        cfg_json = {}
        if not isinstance(r_cfg, Exception) and r_cfg.status_code == 200:
            cfg_json = r_cfg.json() or {}
            result["mode"] = str(cfg_json.get("mode") or "rule").lower()
            result["log_level"] = str(cfg_json.get("log-level") or "info").lower()

        if not isinstance(r_conn, Exception) and r_conn.status_code == 200:
            cdata = r_conn.json() or {}
            up_tot = int(cdata.get("uploadTotal") or 0)
            down_tot = int(cdata.get("downloadTotal") or 0)
            mem_b = int(cdata.get("memory") or 0)
            conns = cdata.get("connections") or []
            now = _mgr.time.time()
            prev_ts = float(_mgr._LAST_TRAFFIC_SAMPLE["ts"] or 0.0)
            dt = now - prev_ts
            if prev_ts > 0 and 0.2 <= dt <= 30.0 and up_tot >= int(_mgr._LAST_TRAFFIC_SAMPLE["up_total"]):
                up_bps = max(0, int((up_tot - int(_mgr._LAST_TRAFFIC_SAMPLE["up_total"])) / dt))
                down_bps = max(0, int((down_tot - int(_mgr._LAST_TRAFFIC_SAMPLE["down_total"])) / dt))
            else:
                up_bps = int(_mgr._LAST_TRAFFIC_SAMPLE["up_bps"]) if dt < 0.2 else 0
                down_bps = int(_mgr._LAST_TRAFFIC_SAMPLE["down_bps"]) if dt < 0.2 else 0
            if dt >= 0.4 or not _mgr._SPEED_HISTORY:
                _mgr._LAST_TRAFFIC_SAMPLE.update(
                    {
                        "ts": now,
                        "up_total": up_tot,
                        "down_total": down_tot,
                        "up_bps": up_bps,
                        "down_bps": down_bps,
                        "memory_bytes": mem_b,
                    }
                )
                _mgr._SPEED_HISTORY.append(
                    {
                        "ts": round(now, 1),
                        "up_bps": up_bps,
                        "down_bps": down_bps,
                        "memory_bytes": mem_b,
                    }
                )
            result["traffic"] = {
                "up_bps": up_bps,
                "down_bps": down_bps,
                "up_total": up_tot,
                "down_total": down_tot,
                "active_connections": len(conns) if isinstance(conns, list) else 0,
                "memory_bytes": mem_b,
            }
            result["speed_history"] = list(_mgr._SPEED_HISTORY)

        proxies: dict[str, Any] = (r_prox.json() or {}).get("proxies") or {}

        ordered_group_names = await _mgr._ordered_group_names(proxies, global_mode=result["mode"] == "global")
        cached = _mgr._cached_delays()

        groups_out: list[dict[str, Any]] = []
        for gname in ordered_group_names:
            ginfo = proxies.get(gname) or {}
            gtype = str(ginfo.get("type") or "Selector")
            gnow = str(ginfo.get("now") or "")
            gall = [str(x) for x in (ginfo.get("all") or [])]
            resolved_leaf, resolved_delay = _mgr._resolve_leaf(proxies, gnow, cached) if gnow else ("", 0)
            cands: list[dict[str, Any]] = []
            for cname in gall:
                cinfo = proxies.get(cname) or {}
                ctype = str(cinfo.get("type") or "")
                cnow = str(cinfo.get("now") or "")
                _, cdelay = _mgr._resolve_leaf(proxies, cname, cached)
                cands.append(
                    {
                        "name": cname,
                        "type": ctype,
                        "is_group": ctype in _mgr._GROUP_TYPES,
                        "udp": bool(cinfo.get("udp", False)),
                        "alive": bool(cinfo.get("alive", cdelay > 0)),
                        "delay_ms": cdelay,
                        "selected": cname == gnow,
                        "resolved_now": cnow,
                    }
                )
            groups_out.append(
                {
                    "name": gname,
                    "type": gtype,
                    "selectable": gtype == "Selector",
                    "now": gnow,
                    "resolved_leaf": resolved_leaf,
                    "resolved_delay_ms": resolved_delay,
                    "icon": str(ginfo.get("icon") or ""),
                    "hidden": bool(ginfo.get("hidden", False)),
                    "test_url": str(ginfo.get("testUrl") or _mgr.DEFAULT_TEST_URL),
                    "total": len(cands),
                    "candidates": cands,
                }
            )

        result["groups"] = groups_out

        # Populate primary group & backwards-compatible flat fields
        primary_name = _mgr._primary_group_name(proxies, ordered_group_names)
        primary = next((g for g in groups_out if g["name"] == primary_name), None)
        if primary is not None:
            result["primary_group"] = primary["name"]
            result["active_node"] = primary["now"]
            result["nodes"] = primary["candidates"]
        auto_g = next((g for g in groups_out if g["type"] == "URLTest"), None)
        fb_g = next((g for g in groups_out if g["type"] == "Fallback"), None)
        if auto_g:
            result["auto_resolved_node"] = auto_g["now"]
        if fb_g:
            result["fallback_resolved_node"] = fb_g["now"]
        keywords = _mgr._region_keywords(store) if store is not None else _mgr.DEFAULT_REGION_KEYWORDS
        result["egress_gate"] = _mgr.egress_gate_snapshot(
            store, primary_group=primary_name,
            locked_groups=_locked_groups(proxies, ordered_group_names, keywords),
            top_google_rule_ok=_top_google_rule_ok(rules, primary_name, cfg_json.get("mode")),
        )
    except Exception as exc:
        result["error"] = str(exc)[:120]
    return result


def _leaf_allowed(proxies, name, keywords):
    info = proxies.get(name, {})
    return (info.get("type") not in _mgr._GROUP_TYPES and not info.get("all") and not info.get("now")
            and str(info.get("type", "")).lower() not in ("direct", "reject", "pass")
            and taiwan_node(name, keywords))


def _automatic_choices(proxies, info, keywords):
    if info.get("type") in ("URLTest", "Fallback", "LoadBalance"):
        choices = info.get("all") or []
        if all(_leaf_allowed(proxies, c, keywords) for c in choices):
            return choices
    return ()


def _locked_groups(proxies, names, keywords):
    """Check live selector chains independently, including Taiwan-only automatic groups."""
    def locked(name):
        seen = set()
        while name not in seen:
            seen.add(name)
            info = proxies.get(name, {})
            target = info.get("now")
            if info.get("type") != "Selector":
                return (_leaf_allowed(proxies, name, keywords)
                        or bool(target and target in _automatic_choices(proxies, info, keywords)))
            if not isinstance(target, str) or target not in (info.get("all") or ()):
                return False
            name = target
        return False

    return [name for name in names
            if (proxies[name].get("type") == "Selector" or _mgr.re.search("google|gemini|ai", name, _mgr.re.I))
            and locked(name)]


def _top_google_rule_ok(rules, primary, mode):
    from .config_builder import LAN_RULES, _google_rules

    if not primary or str(mode).lower() != "rule":
        return False
    return _rule_prefix_matches(rules, [*LAN_RULES, *_google_rules(primary)])


def taiwan_candidates(proxies, primary, keywords):
    """Walk only controllable selectors and Taiwan-only automatic groups."""
    pending, seen, leaves = [primary], set(), []
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        info = proxies.get(name, {})
        if info.get("type") == "Selector":
            pending.extend(reversed(info.get("all") or []))
        elif _leaf_allowed(proxies, name, keywords):
            leaves.append(name)
        else:
            pending.extend(reversed(_automatic_choices(proxies, info, keywords)))
    return leaves


def selector_routes(proxies, node, keywords=_mgr.DEFAULT_REGION_KEYWORDS):
    """Resolve selectors from the leaf upwards. Never traverse a mixed automatic group."""
    if node != "REJECT" and not _leaf_allowed(proxies, node, keywords):
        return {}
    parents = {}
    for name, info in proxies.items():
        if info.get("type") == "Selector":
            for child in info.get("all") or []:
                if isinstance(child, str):
                    parents.setdefault(child, []).append(name)
    reachable = [node]
    reachable.extend(name for name, info in proxies.items()
                     if node in _automatic_choices(proxies, info, keywords))
    routes = {}
    for child in reachable:
        for parent in parents.get(child, ()):
            if parent not in routes:
                routes[parent] = child
                reachable.append(parent)
    return routes


def needs_lock(proxies, routes):
    return any(proxies[name].get("now") != target for name, target in routes.items())


async def read_routes(client):
    reply = await client.get(f"{_mgr.mihomo_controller_url()}/proxies",
                             headers=_mgr._mihomo_headers(), timeout=2.5)
    if reply.status_code != 200:
        raise ValueError(f"FlClash HTTP {reply.status_code}")
    proxies = {k: v for k, v in reply.json()["proxies"].items() if isinstance(v, dict)}
    return proxies, await _mgr._live_primary_group(client, proxies)


async def live_policy_matches(client, config, *, proxies=None, primary=None):
    """Compare the controller's ordered rule prefix, not merely its selected node."""
    from .config_builder import LAN_RULES, _google_rules, policy_prefix

    if proxies is None:
        proxies, primary = await read_routes(client)
    if config is None:
        # An externally provisioned controller can have no local profile.
        if _mgr._profiles_index_path().is_file() and _mgr._load_profiles_store().get("active_profile_id"):
            return False
        expected = [*LAN_RULES, *_google_rules(primary)]
    else:
        try:
            expected = policy_prefix(config)
            if not expected or config.get("mode") != "rule" or config.get("rules", [])[:len(expected)] != expected:
                return False
        except (KeyError, TypeError, AttributeError, ValueError):
            return False

    base, headers = _mgr.mihomo_controller_url(), _mgr._mihomo_headers()
    mode = await client.get(f"{base}/configs", headers=headers, timeout=2.5)
    routing_mode = mode.json().get("mode", "").lower() if mode.status_code == 200 else ""
    if routing_mode not in ("rule", "global") or (routing_mode == "global") != (primary == "GLOBAL"):
        return False
    target = expected[-1].split(",")[-1]
    if target != "REJECT" and target != primary and primary != "GLOBAL":
        return False
    for name, info in proxies.items():
        if not _mgr.re.search("google|gemini|ai", name, _mgr.re.I):
            continue
        if info.get("type") in ("Fallback", "URLTest", "LoadBalance"):
            choices = _automatic_choices(proxies, info, _mgr.DEFAULT_REGION_KEYWORDS)
            if info.get("all") == ["REJECT"] and info.get("now") == "REJECT":
                continue
            if not choices or (info.get("now") and info["now"] not in choices):
                return False
    reply = await client.get(f"{base}/rules", headers=headers, timeout=3.0)
    if reply.status_code != 200:
        return False
    return _rule_prefix_matches(reply.json().get("rules"), expected)


def _rule_prefix_matches(rules, expected):
    if not isinstance(rules, list) or len(rules) < len(expected):
        return False
    for rule, required in zip(rules, expected):
        kind, payload, proxy = required.split(",")[:3]
        if (not isinstance(rule, dict)
                or str(rule.get("type")).replace("-", "").upper() != kind.replace("-", "")
                or rule.get("payload") != payload or rule.get("proxy") != proxy):
            return False
    return True


async def fail_closed(client, state, reason, *, flush=True):
    reason = reason or "无法确认台湾出口锁定"
    state.set_egress_block(reason)
    if flush:
        flushed, detail = await _mgr.close_all_connections(client)
        if not flushed:
            reason = f"{reason}，{detail}"
            state.set_egress_block(reason)
    return False, reason


def routes_verified(proxies, primary, routes, keywords):
    if primary not in routes:
        return False
    for group, target in routes.items():
        info = proxies.get(group, {})
        if (info.get("type") != "Selector" or info.get("now") != target
                or target not in (info.get("all") or ())):
            return False
        if target in routes or target == "REJECT" or _leaf_allowed(proxies, target, keywords):
            continue
        # A selector pointing at an automatic group must also have a safe live leaf.
        info = proxies.get(target, {})
        if info.get("now") not in _automatic_choices(proxies, info, keywords):
            return False
    leaf, _ = _mgr._resolve_leaf(proxies, primary, {}, history=False)
    return leaf == "REJECT" or _leaf_allowed(proxies, leaf, keywords)


async def apply_routes(client, proxies, routes, *, state=None, keywords=_mgr.DEFAULT_REGION_KEYWORDS):
    """Block forwarding through partial updates until controller readback and flush succeed."""
    if state is None:
        state = _mgr.sticky_state(db.get_store())
    state.set_egress_block("正在验证台湾出口锁定")
    try:
        base, headers = _mgr.mihomo_controller_url(), _mgr._mihomo_headers()
        for group, target in routes.items():
            if proxies[group].get("now") == target:
                continue
            reply = await client.put(f"{base}/proxies/{_mgr.quote(group, safe='')}",
                                     headers=headers, json={"name": target}, timeout=5.0)
            if reply.status_code not in (200, 204):
                return await fail_closed(client, state, f"策略组锁定失败：{group} HTTP {reply.status_code}")
        live, primary = await read_routes(client)
        if not routes_verified(live, primary, routes, keywords):
            return await fail_closed(client, state, "无法确认台湾出口锁定")
    except Exception as exc:
        return await fail_closed(client, state, f"策略组锁定失败：{exc}")
    flushed, message = await _mgr.close_all_connections(client)
    if not flushed:
        return await fail_closed(client, state, message or "清理连接失败", flush=False)
    state.set_egress_block("")
    return True, message


async def select_mihomo_node(
    client: httpx.AsyncClient,
    node_name: str,
    *,
    group_name: str | None = None,
    keywords: str = _mgr.DEFAULT_REGION_KEYWORDS,
    store: Any = None,
) -> tuple[bool, str]:
    """Pin every selector that can reach this whitelisted leaf, including nested groups."""
    state = _mgr.sticky_state(db.get_store() if store is None else store)
    async with state.lock:
        return await select_locked(
            client, state, node_name, group_name, keywords, strict=store is not None, check_policy=True,
        )


async def select_locked(client, state, node_name, group_name, keywords, *, strict=True, check_policy=True):
    """Caller holds the same lock as profile replacement through readback and flush."""
    if not taiwan_node(node_name, keywords):
        return False, "仅允许选择台湾白名单节点"
    try:
        proxies, primary = await read_routes(client)
        if check_policy and node_name in taiwan_candidates(proxies, primary, keywords):
            from .config_builder import ensure_policy_locked

            upgrade = await ensure_policy_locked(client, state, proxies, primary)
            if upgrade:
                if not upgrade["ok"]:
                    return False, upgrade["reload_message"]
                proxies, primary = await read_routes(client)
        routes = selector_routes(proxies, node_name, keywords)
        if primary not in routes or (group_name and group_name not in routes):
            if strict or not taiwan_candidates(proxies, primary, keywords):
                return await fail_closed(client, state, "策略组无法锁定至所选台湾白名单节点")
            return False, "策略组无法锁定至所选台湾白名单节点"
        ok, message = await apply_routes(client, proxies, routes, state=state, keywords=keywords)
        if not ok:
            return False, message
        with _mgr._PROFILE_LOCK:
            profiles = _mgr._load_profiles_store()
            active = profiles.get("active_profile_id")
            if active:
                profile = next((p for p in profiles["profiles"] if p.get("id") == active), None)
                if profile is not None:
                    profile["selected_map"] = {**(profile.get("selected_map") or {}), **routes}
                    _mgr._save_profiles_store(profiles)
        return True, f"已将 {len(routes)} 个策略组锁定至台湾节点：{node_name}"
    except Exception as exc:
        return await fail_closed(client, state, f"连接 FlClash 内核失败: {exc}")


async def set_outbound_mode(client: httpx.AsyncClient, mode: str) -> tuple[bool, str]:
    """Do not let a mode switch bypass the protected Google rules."""
    clean = (mode or "").strip().lower()
    if clean not in ("rule", "global"):
        return False, "台湾出口锁定期间仅支持规则模式或已锁定的全局模式"
    base = _mgr.mihomo_controller_url()
    try:
        if clean == "global":
            reply = await client.get(f"{base}/proxies", headers=_mgr._mihomo_headers(), timeout=2.5)
            proxies = reply.json()["proxies"] if reply.status_code == 200 else {}
            node, _ = _mgr._resolve_leaf(proxies, "GLOBAL", {}, history=False)
            routes = selector_routes(proxies, node)
            if "GLOBAL" not in routes or node == "REJECT" or needs_lock(proxies, routes):
                return False, "请先将全局策略组锁定至台湾白名单节点"
        r = await client.patch(
            f"{base}/configs",
            headers=_mgr._mihomo_headers(),
            json={"mode": clean},
            timeout=5.0,
        )
        if r.status_code in (200, 204):
            labels = {"rule": "规则 (Rule)", "global": "全局 (Global)"}
            return True, f"已切换出站模式为：{labels[clean]}"
        return False, f"切换出站模式失败（HTTP {r.status_code}）"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


async def get_active_connections(client: httpx.AsyncClient, *, search: str = "") -> dict[str, Any]:
    """Return active Mihomo connections with full `rule -> group -> node` routing chains."""
    base = _mgr.mihomo_controller_url()
    q = (search or "").strip().lower()
    try:
        r = await client.get(f"{base}/connections", headers=_mgr._mihomo_headers(), timeout=3.0)
        if r.status_code != 200:
            return {"ok": False, "connections": [], "error": f"HTTP {r.status_code}"}
        data = r.json() or {}
        raw_conns = data.get("connections") or []
        now_ts = _mgr.time.time()
        items: list[dict[str, Any]] = []
        for c in raw_conns:
            if not isinstance(c, dict):
                continue
            meta = c.get("metadata") or {}
            host = str(meta.get("host") or meta.get("sniffHost") or meta.get("destinationIP") or "")
            dst_ip = str(meta.get("destinationIP") or "")
            dst_port = str(meta.get("destinationPort") or "")
            net = str(meta.get("network") or "tcp").upper()
            ctype = str(meta.get("type") or "")
            rule = str(c.get("rule") or "")
            rule_payload = str(c.get("rulePayload") or "")
            # Mihomo chains are ordered from leaf -> ... -> root group; reverse for human-friendly Group -> Leaf display
            raw_chains = [str(x) for x in (c.get("chains") or []) if str(x)]
            chains_display = list(reversed(raw_chains))
            rule_label = f"{rule}({rule_payload})" if rule_payload else rule
            if q:
                haystack = f"{host} {dst_ip}:{dst_port} {net} {rule_label} {' '.join(chains_display)}".lower()
                if q not in haystack:
                    continue
            items.append(
                {
                    "id": str(c.get("id") or ""),
                    "host": host,
                    "destination": f"{host or dst_ip}:{dst_port}" if dst_port else (host or dst_ip),
                    "destination_ip": dst_ip,
                    "destination_port": dst_port,
                    "network": net,
                    "inbound_type": ctype,
                    "rule": rule_label,
                    "chains": chains_display,
                    "landing_node": raw_chains[0] if raw_chains else "",
                    "upload": int(c.get("upload") or 0),
                    "download": int(c.get("download") or 0),
                    "start": str(c.get("start") or ""),
                    "captured_at": now_ts,
                }
            )
        items.sort(key=lambda x: (x["download"] + x["upload"]), reverse=True)
        return {
            "ok": True,
            "upload_total": int(data.get("uploadTotal") or 0),
            "download_total": int(data.get("downloadTotal") or 0),
            "memory_bytes": int(data.get("memory") or 0),
            "count": len(items),
            "connections": items[:250],
        }
    except Exception as exc:
        return {"ok": False, "connections": [], "error": str(exc)[:120]}


async def close_single_connection(client: httpx.AsyncClient, conn_id: str) -> tuple[bool, str]:
    cid = (conn_id or "").strip()
    if not cid:
        return False, "连接 ID 不能为空"
    base = _mgr.mihomo_controller_url()
    try:
        r = await client.delete(
            f"{base}/connections/{_mgr.quote(cid, safe='')}",
            headers=_mgr._mihomo_headers(),
            timeout=4.0,
        )
        if r.status_code in (200, 204):
            return True, "已断开指定连接"
        return False, f"断开连接返回 HTTP {r.status_code}"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


async def close_all_connections(client: httpx.AsyncClient) -> tuple[bool, str]:
    """Flush active proxy connections so newly selected FlClash node takes effect immediately."""
    base = _mgr.mihomo_controller_url()
    try:
        r = await client.delete(f"{base}/connections", headers=_mgr._mihomo_headers(), timeout=5.0)
        if r.status_code in (200, 204):
            return True, "已清理全部活跃连接，新请求将立即按最新策略路由"
        return False, f"清理连接返回 HTTP {r.status_code}"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


async def probe_flclash_services(
    controller_client: httpx.AsyncClient, targets: list[str] | None = None,
    proxy_client: httpx.AsyncClient | None = None, *, measure_warm_rtt: bool = False,
) -> list[dict[str, Any]]:
    known = {entry[0] for entry in _mgr.FLCLASH_SERVICE_TARGETS}
    if targets is not None and (not isinstance(targets, list)
                                or any(not isinstance(key, str) or key not in known for key in targets)):
        raise ValueError("无效的服务探测目标")
    if proxy_client is None:
        async with _mgr.httpx.AsyncClient(
            proxy=f"http://127.0.0.1:{_mgr.mihomo_proxy_port()}", trust_env=False,
            timeout=6.0, follow_redirects=False,
            limits=_mgr.httpx.Limits(max_keepalive_connections=16, max_connections=16),
        ) as client:
            return await _mgr.probe_flclash_services(
                controller_client, targets, client, measure_warm_rtt=True
            )

    selected = [entry for entry in _mgr.FLCLASH_SERVICE_TARGETS if not targets or entry[0] in targets]
    sem = _mgr.asyncio.Semaphore(8)

    async def check(url: str, trace: bool, timeout: float, *, warm: bool = False) -> dict[str, Any]:
        async with sem:
            start = _mgr.time.monotonic()
            result: dict[str, Any] = {"ip": "", "region": "", "status": "failed"}
            try:
                response = await _mgr.asyncio.wait_for(proxy_client.get(url, timeout=timeout, headers=_mgr._SERVICE_HEADERS), timeout)
                code = response.status_code
                if 200 <= code < 400 or code in (401, 405):
                    result["status"] = "available"
                elif code in (403, 451):
                    result["status"] = "restricted"
                if trace and code == 200:
                    fields = dict(line.split("=", 1) for line in response.text.splitlines() if "=" in line)
                    result["ip"] = fields.get("ip", "").strip()
                    result["region"] = fields.get("loc", "").strip().upper()
            except (_mgr.httpx.TimeoutException, _mgr.asyncio.TimeoutError):
                result["status"] = "timeout"
            except Exception:
                # A failed service or fallback trace must not discard the rest of the batch.
                result["status"] = "failed"
            cold_ms = round((_mgr.time.monotonic() - start) * 1000)
            delay_ms = cold_ms
            if warm and result["status"] in ("available", "restricted"):
                w_timeout = min(2.5, timeout)
                w_start = _mgr.time.monotonic()
                try:
                    await _mgr.asyncio.wait_for(
                        proxy_client.get(url, timeout=w_timeout, headers=_mgr._SERVICE_HEADERS),
                        w_timeout,
                    )
                    warm_ms = round((_mgr.time.monotonic() - w_start) * 1000)
                    delay_ms = min(cold_ms, warm_ms)
                except Exception:
                    pass
            result["delay_ms"] = delay_ms
            result["checked_at"] = _mgr.time.time()
            return result

    fallback, *results = await _mgr.asyncio.gather(
        check("https://www.cloudflare.com/cdn-cgi/trace", True, 4.0, warm=False),
        *(check(url, trace, 6.0, warm=measure_warm_rtt) for _, _, url, trace in selected),
    )
    connections = await _mgr.get_active_connections(controller_client)
    active = connections.get("connections") or connections.get("items") or []
    nodes = {c["host"].lower().rstrip("."): c["landing_node"] for c in active if c.get("landing_node")}
    for (key, _, url, _), result in zip(selected, results):
        if not result["ip"] and result["status"] in ("available", "restricted"):
            result["ip"], result["region"] = fallback["ip"], fallback["region"]
        result["node"] = nodes.get(_mgr.httpx.URL(url).host, "")
        if result["checked_at"] >= _mgr._SERVICE_PROBE_CACHE.get(key, {}).get("checked_at", 0):
            _mgr._SERVICE_PROBE_CACHE[key] = result
    return _mgr.get_flclash_services_status()


async def probe_ai_targets() -> dict[str, Any]:
    """Probe real end-to-end latency & landing exit IP/Region through local FlClash mixed-port (`127.0.0.1:7890`)."""
    proxy_url = f"http://127.0.0.1:{_mgr.mihomo_proxy_port()}"
    targets = [
        ("aistudio", "Google AI Studio", "https://aistudio.google.com/generate_204"),
        ("anthropic", "Claude / Anthropic", "https://api.anthropic.com"),
        ("discord", "Discord API", "https://discord.com/api/v10/gateway"),
    ]
    results: dict[str, Any] = {}
    exit_info: dict[str, str] = {"ip": "", "loc": "", "colo": "", "warp": ""}

    async with _mgr.httpx.AsyncClient(
        proxy=proxy_url,
        trust_env=False,
        timeout=6.0,
        follow_redirects=False,
    ) as pclient:

        async def _check_site(key: str, label: str, url: str) -> None:
            t0 = _mgr.time.monotonic()
            try:
                resp = await pclient.get(url)
                ms = int((_mgr.time.monotonic() - t0) * 1000)
                results[key] = {
                    "label": label,
                    "ok": resp.status_code < 500,
                    "status_code": resp.status_code,
                    "latency_ms": ms,
                }
            except Exception as exc:
                results[key] = {
                    "label": label,
                    "ok": False,
                    "status_code": 0,
                    "latency_ms": -1,
                    "error": str(exc)[:80],
                }

        async def _check_trace() -> None:
            try:
                r = await pclient.get("https://www.cloudflare.com/cdn-cgi/trace")
                if r.status_code == 200:
                    for line in r.text.splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            if k in exit_info:
                                exit_info[k] = v.strip()
            except Exception:
                pass

        await _mgr.asyncio.gather(
            *(_check_site(k, lbl, u) for k, lbl, u in targets),
            _check_trace(),
        )

    return {
        "ok": True,
        "proxy_url": proxy_url,
        "exit": exit_info,
        "targets": results,
    }


# ==============================================================================
# Empty responses for clients using the retired log collector.
# ==============================================================================


def get_mihomo_logs(*, level: str = "all", search: str = "", limit: int = 150) -> dict[str, Any]:
    return {"ok": True, "total_buffered": 0, "count": 0, "logs": []}


def clear_mihomo_logs() -> dict[str, Any]:
    return {"ok": True, "count": 0}
