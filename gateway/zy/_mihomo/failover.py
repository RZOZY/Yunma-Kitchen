"""Region matching, node delay measurements and sticky failover policy."""
from __future__ import annotations

from typing import Any

import httpx

from .. import mihomo_mgr as _mgr


_TAIWAN = r"^TW (?:Fixed )?[123]$"
TW_PRIORITY = ("TW Fixed 1", "TW Fixed 2", "TW Fixed 3", "TW 1", "TW 2", "TW 3")


def taiwan_node(name: str, keywords: str = _mgr.DEFAULT_REGION_KEYWORDS) -> bool:
    if name not in TW_PRIORITY or not _mgr.re.fullmatch(_TAIWAN, name):
        return False
    try:
        return bool(keywords.strip() and _mgr.re.search(keywords.strip(), name, _mgr.re.I))
    except (_mgr.re.error, OverflowError, RecursionError):
        return False


def leaf_type(info):
    kind = str(info.get("type") or "").lower().replace("-", "")
    return bool(kind and kind not in {
        "direct", "reject", "rejectdrop", "pass", "compatible", "select", "selector",
        "urltest", "fallback", "loadbalance", "relay",
    } and not info.get("all") and not info.get("now") and not info.get("dialer-proxy"))


def match_region_keywords(node_name: str, keywords_expr: str) -> bool:
    name, expr = node_name.strip(), keywords_expr.strip()
    if not name or not expr or name.upper() in _mgr._BUILTIN_NON_LEAF or _mgr._INFO_NODE.search(name):
        return False
    try:
        return _mgr.re.search(expr, name, _mgr.re.IGNORECASE) is not None
    except (_mgr.re.error, OverflowError, RecursionError):
        return any(part.strip().casefold() in name.casefold() for part in expr.split("|") if part.strip())


def _candidate_names(nodes: list[dict[str, Any]], keywords: str) -> list[str]:
    available = {n["name"] for n in nodes if not n.get("is_group") and leaf_type(n)}
    return [name for name in TW_PRIORITY if name in available and taiwan_node(name, keywords)]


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
    """Expand manual selectors only, including provider leaves."""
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
            if group.get("type") != "Selector":
                continue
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
    # The lock path has just read back these exact leaves. Do not expand them
    # against a second (possibly different) group discovery response.
    direct = bool(node_names and not group_name and group_delays is None
                  and all(name in TW_PRIORITY for name in node_names))
    proxies = {}
    if direct:
        names = list(dict.fromkeys(node_names))
    else:
        try:
            response = await client.get(f"{base}/proxies", headers=headers, timeout=2.0)
            entries = response.json().get("proxies", {}) if response.status_code == 200 else {}
            proxies = {k: v for k, v in entries.items() if isinstance(v, dict)}
        except (_mgr.httpx.HTTPError, ValueError, AttributeError, TimeoutError):
            pass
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
                if response.status_code in (408, 504):
                    return -1
                if response.status_code == 200:
                    delay = response.json().get("delay")
                    if type(delay) is int and delay > 0:
                        return delay
                if direct and len(names) == 1:
                    raise ValueError("台湾出口探针响应无效")
            except (httpx.TimeoutException, TimeoutError):
                return -1
            except (httpx.HTTPError, ValueError, TypeError, OverflowError, AttributeError):
                if direct and len(names) == 1:
                    raise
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
        apply_routes, fail_closed, probe_leaf, read_routes, routes_verified,
        select_locked, selector_routes, taiwan_candidates,
    )

    state = _mgr.sticky_state(store)
    async with state.lock:
        async def block(detail):
            _, message = await fail_closed(client, state, detail)
            return {"ok": False, "switched": False, "message": message}

        def timeout(detail):
            grace = state.transient_failure(detail)
            return {"ok": grace, "switched": False, "message": detail}

        try:
            keywords = _mgr._region_keywords(store)
            saved = store.get_setting("mihomo_selected_node", "").strip()
            automatic = store.get_setting("mihomo_auto_failover", "1") == "1"
            if state.config_block_reason:
                return {"ok": False, "switched": False, "message": state.config_block_reason}
            if state.decision != "block" and (
                state.verified_keywords != keywords or not taiwan_node(state.selected_node, keywords)
            ):
                return await block("台湾出口授权策略已变更")
            stamp = state.config_stamp()
            if state.decision != "block" and state.verified_config != stamp:
                return await block("台湾出口配置已变更")
            proxies, primary = await read_routes(client)
            live = proxies.get(primary, {}).get("now") or ""
            state.live_leaf = live
            routes = selector_routes(proxies, live, keywords, primary=primary)
            intact = live != "REJECT" and routes_verified(proxies, primary, routes, keywords)
            # Reject any observed drift before another controller request can time out.
            if state.decision != "block" and (not intact or live != state.selected_node):
                return await block("台湾出口锁定已偏离")
            upgrade = await ensure_policy_locked(client, state, proxies, primary, keywords=keywords)
            if upgrade:
                return {"ok": upgrade["ok"] and not state.egress_blocked,
                        "switched": upgrade["ok"], "message": upgrade["reload_message"]}
            candidates = taiwan_candidates(proxies, primary, keywords)
            if not candidates:
                reject = selector_routes(proxies, "REJECT", keywords, primary=primary)
                if reject and not routes_verified(proxies, primary, reject, keywords):
                    await apply_routes(client, proxies, reject, state=state, keywords=keywords)
                    return {"ok": False, "switched": False, "message": state.egress_block_reason}
                return await block("没有可用的台湾白名单节点")

            generation = _mgr._DELAY_GENERATION

            def policy_changed():
                return (generation != _mgr._DELAY_GENERATION or keywords != _mgr._region_keywords(store)
                        or saved != store.get_setting("mihomo_selected_node", "").strip()
                        or automatic != (store.get_setting("mihomo_auto_failover", "1") == "1"))

            current = live if live == state.selected_node or saved not in candidates else saved
            target = (generation, primary, current)
            if state.target != target:
                state.target, state.streak = target, 0

            if not force_failover and intact and live == current:
                try:
                    delay = await probe_leaf(client, live)
                except (httpx.TimeoutException, TimeoutError):
                    delay = -1
                except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                    delay = 0
                if policy_changed():
                    return await block("台湾出口策略已变更")
                if delay > 0:
                    state.streak = 0
                    return {"ok": state.verified(live, keywords, stamp), "switched": False}
                state.streak += 1
                result = timeout("台湾出口探针超时") if delay == -1 else await block("台湾出口探针异常")
                if not automatic or state.streak < fail_threshold:
                    return result
                reason = reason or f"节点连续 {state.streak} 次探测失败"
                candidates = [name for name in candidates if name != live]
            elif force_failover:
                reason = reason or "手动触发容灾择优"
            else:
                state.set_egress_block("正在恢复台湾出口锁定")
                reason = reason or "恢复台湾出口锁定"
                if saved in candidates:
                    candidates = [saved, *(n for n in candidates if n != saved)]

            # Discovery probes rank reachable candidates only. A new selection always
            # needs its own post-switch readback and probe before forwarding resumes.
            if not candidates:
                return {"ok": False, "switched": False, "message": "没有可用的台湾备用节点"}
            delays = await _mgr.test_nodes_delay(
                client, node_names=candidates, test_url=_mgr.DEFAULT_TEST_URL, timeout_ms=2000,
            )
            if policy_changed():
                return await block("台湾出口策略已变更")
            best = next((n for n in candidates if delays.get(n, -1) > 0), None)
            if not best:
                if force_failover:
                    timeout("台湾白名单节点均不可用")
                return {"ok": False, "switched": False, "message": "台湾白名单节点均不可用"}
            ok, message = await select_locked(client, state, best, primary, keywords, check_policy=False)
            if not ok:
                return {"ok": False, "switched": False, "message": message}
            store.set_settings({
                "mihomo_selected_node": best,
                "mihomo_last_failover_at": str(int(_mgr.time.time())),
                "mihomo_last_failover_reason": reason,
            })
            state.streak = 0
            return {"ok": True, "switched": best != live or not intact, "best_node": best, "reason": reason}
        except (httpx.TimeoutException, TimeoutError):
            return timeout("台湾出口控制器超时")
        except Exception as exc:
            return await block(f"台湾出口验证失败：{str(exc)[:120]}")


async def maybe_run_sticky_failover(client: httpx.AsyncClient, store: Any) -> None:
    state = _mgr.sticky_state(store)
    now = _mgr.time.monotonic()
    if state.lock.locked() or now - state.last_check < 30:
        return
    state.last_check = now
    await _mgr.evaluate_sticky_failover(client, store)
