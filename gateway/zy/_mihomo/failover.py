"""Region matching, node delay measurements and sticky failover policy."""
from __future__ import annotations

from typing import Any

import httpx

from .. import mihomo_mgr as _mgr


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
        and _mgr.match_region_keywords(node["name"], keywords)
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
    state = _mgr.sticky_state(store)
    async with state.lock:
        unchanged = {"ok": True, "switched": False}
        if (store.get_setting("mihomo_proxy_enabled", "1") != "1"
                or (not force_failover and store.get_setting("mihomo_auto_failover", "1") != "1")):
            state.streak = 0
            return unchanged

        region_keywords = _mgr._region_keywords(store)
        sticky_node = store.get_setting("mihomo_selected_node", "").strip()
        generation = _mgr._DELAY_GENERATION
        try:
            response = await client.get(f"{_mgr.mihomo_controller_url()}/proxies", headers=_mgr._mihomo_headers(), timeout=2.5)
            if response.status_code != 200:
                return {"ok": False, "switched": False, "message": f"FlClash HTTP {response.status_code}"}
            proxies = {k: v for k, v in response.json()["proxies"].items() if isinstance(v, dict)}
        except (_mgr.httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return {"ok": False, "switched": False, "message": str(exc)[:120]}

        primary_group = await _mgr._live_primary_group(client, proxies)
        group = proxies.get(primary_group, {})
        group_all = [name for name in group.get("all") or [] if isinstance(name, str)]
        group_now = group.get("now") or ""
        # Provider leaves may exist only in 'all'. Nested groups cannot be selected as leaves.
        nodes = [{"name": name, "type": proxies.get(name, {}).get("type")} for name in group_all]
        candidate_nodes = _mgr._candidate_names(nodes, region_keywords)
        if not candidate_nodes:
            state.streak = 0
            return unchanged

        current_node = sticky_node if sticky_node in group_all else group_now
        in_whitelist = bool(current_node and current_node in candidate_nodes)
        target = (generation, primary_group, current_node)
        if state.target != target:
            state.target, state.streak = target, 0

        if force_failover:
            failover_reason = reason or "手动触发容灾择优"
        elif not in_whitelist:
            failover_reason = reason or ("当前节点不在地区白名单" if current_node else "未设置主节点")
        else:
            probe = await _mgr.test_nodes_delay(
                client, node_names=[current_node], test_url=_mgr.DEFAULT_TEST_URL, timeout_ms=2000,
            )
            if generation != _mgr._DELAY_GENERATION:
                return unchanged
            delay_ms = probe.get(current_node, -1)
            if delay_ms > 0:
                state.streak = 0
                if delay_ms <= _mgr.STICKY_DELAY_MAX_MS:
                    return unchanged
                failover_reason = f"高延迟劣化 ({delay_ms}ms > {_mgr.STICKY_DELAY_MAX_MS}ms)"
            else:
                state.streak += 1
                if state.streak < fail_threshold:
                    return unchanged
                failover_reason = f"节点连续 {state.streak} 次探测超时"

        delays = await _mgr.test_nodes_delay(
            client, node_names=candidate_nodes, test_url=_mgr.DEFAULT_TEST_URL, timeout_ms=2000,
        )
        reachable = [name for name in candidate_nodes if delays.get(name, -1) > 0]
        if not reachable or generation != _mgr._DELAY_GENERATION:
            return unchanged
        # An existing /select request or peer update can supersede in-flight probes.
        if (store.get_setting("mihomo_selected_node", "").strip() != sticky_node
                or _mgr._region_keywords(store) != region_keywords
                or store.get_setting("mihomo_proxy_enabled", "1") != "1"
                or (not force_failover and store.get_setting("mihomo_auto_failover", "1") != "1")):
            state.streak = 0
            return unchanged
        # A faster healthy node always precedes every node over the threshold.
        best_node = min(reachable, key=delays.__getitem__)
        switched = best_node != current_node or best_node != group_now
        if switched:
            ok, message = await _mgr.select_mihomo_node(client, best_node, group_name=primary_group)
            if not ok:
                return {"ok": False, "switched": False, "message": message}
            await _mgr.close_all_connections(client)
        store.set_settings({
            "mihomo_selected_node": best_node,
            "mihomo_last_failover_at": str(int(_mgr.time.time())),
            "mihomo_last_failover_reason": failover_reason,
        })
        state.streak = 0
        store.peer.schedule_mihomo_action({
            "op": "select", "name": best_node, "group": primary_group, "flush": switched,
        })
        return {"ok": True, "switched": switched, "best_node": best_node, "reason": failover_reason}


async def maybe_run_sticky_failover(client: httpx.AsyncClient, store: Any) -> None:
    state = _mgr.sticky_state(store)
    now = _mgr.time.monotonic()
    if state.lock.locked() or now - state.last_check < 30:
        return
    state.last_check = now
    try:
        await _mgr.evaluate_sticky_failover(client, store)
    except Exception:
        # A controller outage must not interrupt the gateway ticker.
        return
