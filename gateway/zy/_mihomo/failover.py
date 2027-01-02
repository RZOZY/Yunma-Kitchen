"""Region matching, node delay measurements and sticky failover policy."""
from __future__ import annotations

from typing import Any

import httpx

from .. import mihomo_mgr as _mgr


_TAIWAN = r"台湾|臺灣|台灣|🇹🇼|(?<![a-z])(?:TW|Taiwan)(?![a-z])"


def taiwan_node(name: str, keywords: str = _mgr.DEFAULT_REGION_KEYWORDS) -> bool:
    # A custom expression may narrow the Taiwan list, never extend it to other regions.
    return _mgr.match_region_keywords(name, _TAIWAN) and (
        keywords == _mgr.DEFAULT_REGION_KEYWORDS or _mgr.match_region_keywords(name, keywords)
    )


def match_region_keywords(node_name: str, keywords_expr: str) -> bool:
    name, expr = node_name.strip(), keywords_expr.strip()
    if not name or not expr or name.upper() in _mgr._BUILTIN_NON_LEAF or _mgr._INFO_NODE.search(name):
        return False
    try:
        return _mgr.re.search(expr, name, _mgr.re.IGNORECASE) is not None
    except (_mgr.re.error, OverflowError, RecursionError):
        return any(part.strip().casefold() in name.casefold() for part in expr.split("|") if part.strip())


def _candidate_names(nodes: list[dict[str, Any]], keywords: str) -> list[str]:
    return list(dict.fromkeys(
        node["name"] for node in nodes
        if not node.get("is_group") and node.get("type") not in _mgr._GROUP_TYPES
        and taiwan_node(node["name"], keywords)
    ))


def _region_keywords(store: Any) -> str:
    return store.get_setting("mihomo_region_allow_keywords", _mgr.DEFAULT_REGION_KEYWORDS).strip() or _mgr.DEFAULT_REGION_KEYWORDS


def build_sticky_policy_snapshot(status_dict: dict[str, Any], store: Any) -> dict[str, Any]:
    nodes = status_dict.get("nodes") or []
    active = status_dict.get("active_node") or ""
    if not nodes and status_dict.get("groups"):
        groups = {group["name"]: group for group in status_dict["groups"]}
        primary = status_dict.get("primary_group") or _mgr._primary_group_name(groups, list(groups))
        group = groups.get(primary, {})
        nodes = group.get("candidates") or []
        active = group.get("now") or active
    keywords = _mgr._region_keywords(store) if store is not None else _mgr.DEFAULT_REGION_KEYWORDS
    candidates = _mgr._candidate_names(nodes, keywords)
    saved = store.get_setting("mihomo_selected_node", "").strip() if store is not None else ""
    sticky = saved if saved and any(n["name"] == saved for n in nodes) else active or saved
    delay = next((n.get("delay_ms") for n in nodes if n["name"] == sticky), 0)
    try:
        last_at = float(store.get_setting("mihomo_last_failover_at", "0")) if store is not None else 0.0
    except ValueError:
        last_at = 0.0
    return {
        "sticky_node": sticky,
        "sticky_delay_ms": int(delay or 0),
        "region_keywords": keywords,
        "auto_failover": store is None or store.get_setting("mihomo_auto_failover", "1") == "1",
        "candidate_count": len(candidates),
        "candidate_nodes": candidates,
        "last_failover_at": last_at,
        "last_failover_reason": store.get_setting("mihomo_last_failover_reason", "") if store is not None else "",
    }


def _delay_targets(proxies: dict, group_name: str | None, node_names: list[str] | None) -> list[str]:
    """Expand nested groups, including providers whose leaves appear only in 'all'."""
    groups = {k for k, v in proxies.items() if v.get("type") in _mgr._GROUP_TYPES}
    if node_names:
        roots = node_names
    elif group_name:
        roots = [group_name] if group_name in groups else []
    else:
        roots = [k for k in proxies if k not in groups] + [k for k in proxies if k in groups]
    pending = list(reversed(roots))
    seen = set()
    leaves = []
    while pending and len(leaves) < 300:
        name = pending.pop()
        if not isinstance(name, str) or not name or name in seen:
            continue
        seen.add(name)
        if name in groups:
            group = proxies[name]
            children = group.get("all")
            if group.get("now"):
                pending.append(group["now"])
            if isinstance(children, list):
                pending.extend(reversed(children))
        elif name not in _mgr._BUILTIN_NON_LEAF:
            leaves.append(name)
    return leaves


async def test_nodes_delay(
    client: httpx.AsyncClient,
    node_names: list[str] | None = None,
    *,
    group_name: str | None = None,
    test_url: str = _mgr.DEFAULT_TEST_URL,
    timeout_ms: int = 2200,
    group_delays: dict[str, int] | None = None,
) -> dict[str, int]:
    """Return measured leaves only. Resolve group selections from the same discovery response."""
    base = _mgr.mihomo_controller_url()
    headers = _mgr._mihomo_headers()
    resolved_url = _mgr.TEST_URL_PRESETS.get(test_url.strip().lower(), test_url.strip()) or _mgr.DEFAULT_TEST_URL
    t_ms = max(800, min(int(timeout_ms), 8000))
    generation = _mgr._DELAY_GENERATION
    try:
        response = await client.get(f"{base}/proxies", headers=headers, timeout=2.0)
        entries = response.json().get("proxies", {}) if response.status_code == 200 else {}
        proxies = {k: v for k, v in entries.items() if isinstance(v, dict)}
    except (_mgr.httpx.HTTPError, ValueError, AttributeError, TimeoutError):
        proxies = {}
    names = _mgr._delay_targets(proxies, group_name, node_names)
    sem = _mgr.asyncio.Semaphore(32)

    async def probe(name: str) -> int:
        async with sem:
            try:
                response = await client.get(
                    f"{base}/proxies/{_mgr.quote(name, safe='')}/delay",
                    params={"timeout": str(t_ms), "url": resolved_url},
                    headers=headers, timeout=t_ms / 1000.0 + 0.5,
                )
                if response.status_code == 200:
                    delay = int(response.json().get("delay") or 0)
                    return delay if delay > 0 else -1
            except (_mgr.httpx.HTTPError, ValueError, TypeError, OverflowError, AttributeError, TimeoutError):
                pass
            return -1

    delays = dict(zip(names, await _mgr.asyncio.gather(*(probe(name) for name in names))))
    with _mgr._PROFILE_LOCK:
        if generation != _mgr._DELAY_GENERATION:
            return {}  # A different profile became active while probes were in flight.
        _mgr.record_delay_cache(delays)
        cached = _mgr._cached_delays()
    if group_delays is not None:
        for name, info in proxies.items():
            if info.get("type") in _mgr._GROUP_TYPES:
                _, delay = _mgr._resolve_leaf(proxies, name, cached, history=False)
                if delay:
                    group_delays[name] = delay
    return delays


async def evaluate_sticky_failover(
    client: httpx.AsyncClient,
    store: Any,
    *,
    force_failover: bool = False,
    reason: str = "",
    fail_threshold: int = _mgr.STICKY_FAIL_STREAK_THRESHOLD,
) -> dict[str, Any]:
    from .config_builder import ensure_policy_locked
    from .runtime import (
        apply_routes, fail_closed, read_routes, routes_verified, select_locked, selector_routes, taiwan_candidates,
    )

    state = _mgr.sticky_state(store)
    async with state.lock:
        result = {"ok": True, "switched": False}
        if not _mgr.sticky_enabled(store):
            state.enabled = False
            state.streak = 0
            return result
        automatic = store.get_setting("mihomo_auto_failover", "1") == "1"

        region_keywords = _mgr._region_keywords(store)
        sticky_node = store.get_setting("mihomo_selected_node", "").strip()
        generation = _mgr._DELAY_GENERATION
        try:
            proxies, primary_group = await read_routes(client)
            upgrade = await ensure_policy_locked(client, state, proxies, primary_group)
            if upgrade:
                if not upgrade["ok"]:
                    return {"ok": False, "switched": False, "message": upgrade["reload_message"]}
                result["switched"] = True
                generation = _mgr._DELAY_GENERATION
                proxies, primary_group = await read_routes(client)
            group_now, _ = _mgr._resolve_leaf(proxies, primary_group, {}, history=False)
            candidate_nodes = taiwan_candidates(proxies, primary_group, region_keywords)
        except Exception as exc:
            _, message = await fail_closed(client, state, str(exc)[:120])
            return {"ok": False, "switched": False, "message": message}

        async def block_foreign_exit(message):
            blocked = selector_routes(proxies, "REJECT")
            if primary_group not in blocked:
                _, message = await fail_closed(client, state, message)
            elif state.route_block_reason or not routes_verified(proxies, primary_group, blocked, region_keywords):
                ok, detail = await apply_routes(client, proxies, blocked, state=state)
                if not ok:
                    message += "，" + detail
            return {"ok": False, "switched": False, "message": message}

        if not candidate_nodes:
            state.streak = 0
            return await block_foreign_exit("没有可用的台湾白名单节点，拒绝切换")

        # A saved preference is not evidence that a foreign live exit is safe.
        in_whitelist = group_now in candidate_nodes
        current_node = sticky_node if in_whitelist and sticky_node in candidate_nodes else group_now
        target = (generation, primary_group, current_node)
        if state.target != target:
            state.target, state.streak = target, 0

        if in_whitelist:
            routes = selector_routes(proxies, current_node, region_keywords)
            if state.route_block_reason or not routes_verified(proxies, primary_group, routes, region_keywords):
                state.set_egress_block("正在恢复台湾出口锁定")
                ok, message = await select_locked(client, state, current_node, primary_group, region_keywords)
                if not ok:
                    return {"ok": False, "switched": False, "message": message}
                result.update(switched=True, best_node=current_node, reason="恢复台湾出口锁定")
                group_now = current_node
            if not automatic and not force_failover:
                return result
        elif group_now != "REJECT":
            state.set_egress_block("当前出口未锁定至台湾")
        if force_failover:
            failover_reason = reason or "手动触发容灾择优"
        elif not in_whitelist:
            failover_reason = reason or ("当前节点不在地区白名单" if current_node else "未设置主节点")
        else:
            probe = await _mgr.test_nodes_delay(
                client, node_names=[current_node], test_url=_mgr.DEFAULT_TEST_URL, timeout_ms=2000,
            )
            if generation != _mgr._DELAY_GENERATION:
                return result
            delay_ms = probe.get(current_node, -1)
            if delay_ms > 0:
                state.streak = 0
                if delay_ms <= _mgr.STICKY_DELAY_MAX_MS:
                    return result
                failover_reason = f"高延迟劣化 ({delay_ms}ms > {_mgr.STICKY_DELAY_MAX_MS}ms)"
            else:
                state.streak += 1
                if state.streak < fail_threshold:
                    return result
                failover_reason = f"节点连续 {state.streak} 次探测超时"

        delays = await _mgr.test_nodes_delay(
            client, node_names=candidate_nodes, test_url=_mgr.DEFAULT_TEST_URL, timeout_ms=2000,
        )
        reachable = [name for name in candidate_nodes if delays.get(name, -1) > 0]
        # An existing /select request or peer update can supersede in-flight probes.
        if (generation != _mgr._DELAY_GENERATION
                or store.get_setting("mihomo_selected_node", "").strip() != sticky_node
                or _mgr._region_keywords(store) != region_keywords
                or not _mgr.sticky_enabled(store)
                or (store.get_setting("mihomo_auto_failover", "1") == "1") != automatic):
            state.streak = 0
            if state.egress_blocked:
                _, message = await fail_closed(client, state, "策略已变更，需重新验证台湾出口")
                return {"ok": False, "switched": False, "message": message}
            return result
        if not reachable:
            if not in_whitelist:
                return await block_foreign_exit("台湾白名单节点均不可用")
            return {**result, "ok": False, "message": "台湾白名单节点均不可用"}
        if not in_whitelist and not force_failover and sticky_node in reachable:
            best_node = sticky_node
        else:
            best_node = min(reachable, key=delays.__getitem__)
        switched = best_node != current_node or best_node != group_now
        if switched:
            ok, message = await select_locked(client, state, best_node, primary_group, region_keywords)
            if not ok:
                return {"ok": False, "switched": False, "message": message}
        store.set_settings({
            "mihomo_selected_node": best_node,
            "mihomo_last_failover_at": str(int(_mgr.time.time())),
            "mihomo_last_failover_reason": failover_reason,
        })
        state.streak = 0
        store.peer.schedule_mihomo_action({
            "op": "select", "name": best_node, "group": primary_group, "flush": switched,
        })
        return {"ok": True, "switched": switched or result["switched"],
                "best_node": best_node, "reason": failover_reason}


async def maybe_run_sticky_failover(client: httpx.AsyncClient, store: Any) -> None:
    state = _mgr.sticky_state(store)
    now = _mgr.time.monotonic()
    if state.lock.locked() or now - state.last_check < 30:
        return
    state.last_check = now
    try:
        if _mgr.sticky_enabled(store):
            await _mgr.evaluate_sticky_failover(client, store)
        else:
            state.enabled = False
        # Renew the API's time-limited decision even when no selector changed.
        state.publish_gate()
    except Exception as exc:
        from .runtime import fail_closed

        await fail_closed(client, state, f"台湾出口验证失败：{str(exc)[:120]}")
