"""Override rules, safe configuration generation and on-disk controller reloads."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from .. import db, mihomo_mgr as _mgr
from .failover import TW_PRIORITY, leaf_type, taiwan_node


LAN_RULES = [
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
]


GOOGLE_DOMAINS = (
    "aistudio.google.com", "makersuite.google.com", "makersuite-pa.googleapis.com",
    "generativelanguage.googleapis.com", "gemini.google.com", "ai.google.dev",
    "google.com", "googleapis.com", "googleusercontent.com", "gstatic.com",
    "googleapis.cn", "google.dev", "google.ai", "googlevideo.com", "gvt1.com",
)


def _google_rules(target: str) -> list[str]:
    return [f"DOMAIN-SUFFIX,{domain},{target}" for domain in GOOGLE_DOMAINS]


def _protected_domain_rule(rule: str) -> bool:
    parts = rule.lower().split(",", 2)
    if len(parts) < 3 or parts[0].strip() not in ("domain", "domain-suffix"):
        return False
    name = parts[1].strip().rstrip(".")
    return name in GOOGLE_DOMAINS or any(name.endswith("." + domain) for domain in GOOGLE_DOMAINS)


def _lock_groups(groups, proxies, keywords=_mgr.DEFAULT_REGION_KEYWORDS):
    for group in groups:
        if _mgr.re.search("google|gemini|ai", group["name"], _mgr.re.I):
            group["type"] = "select"
    primary = next((g for g in groups if g["type"] == "select" and not g.get("hidden")), None)
    if primary is None:
        name = "ZY-Taiwan"
        taken = {g["name"] for g in groups + proxies}
        while name in taken:
            name += "-TW"
        primary = {"name": name, "type": "select"}
        groups.insert(0, primary)
    if "," in primary["name"] or primary["name"].upper() in _mgr._BUILTIN_NON_LEAF:
        raise ValueError("主策略组名称无效")
    available = {p["name"] for p in proxies if leaf_type(p)}
    candidates = [name for name in TW_PRIORITY if name in available and taiwan_node(name, keywords)]
    for group in groups:
        name = group["name"]
        relevant = _mgr.re.search("google|gemini|ai", name, _mgr.re.I)
        if not (group is primary or (group["type"] == "select" and name.lower() == "proxy")
                or relevant):
            continue
        # Provider expansion or a cached DIRECT selection must not bypass this list.
        for key in ("use", "include-all", "include-all-proxies", "include-all-providers",
                    "filter", "exclude-filter", "exclude-type"):
            group.pop(key, None)
        group["proxies"] = list(candidates) or ["REJECT"]
    return primary["name"], bool(candidates)


def load_override_rules() -> list[str]:
    """Load user-configured high-priority prepend rules (e.g. DOMAIN-SUFFIX,anthropic.com,StaticGroup)."""
    p = _mgr._override_rules_path()
    if not p.is_file():
        return []
    try:
        data = _mgr.json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            return [str(r).strip() for r in data["rules"] if str(r).strip()]
    except Exception:
        pass
    return []


def save_override_rules(rules: list[str]) -> list[str]:
    cleaned = [str(r).strip() for r in (rules or []) if str(r).strip() and not str(r).strip().startswith("#")]
    if any(len(rule.splitlines()) != 1 or "\x00" in rule for rule in cleaned):
        raise ValueError("每条规则必须是单行文本")
    _mgr._override_rules_path().write_text(
        _mgr.json.dumps({"rules": cleaned, "updated_at": _mgr.time.time()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cleaned


def _maybe_decode_base64_yaml(raw_text: str) -> str:
    """If a subscription returns base64-encoded YAML, decode it transparently."""
    stripped = (raw_text or "").strip()
    if not stripped or "proxies:" in stripped or "proxy-providers:" in stripped:
        return raw_text
    if "\n" not in stripped and len(stripped) > 32:
        pad = "=" * ((4 - len(stripped) % 4) % 4)
        for decoder in (_mgr.base64.b64decode, _mgr.base64.urlsafe_b64decode):
            try:
                dec = decoder(stripped + pad).decode("utf-8")
                if "proxies:" in dec or "proxy-providers:" in dec:
                    return dec
            except Exception:
                continue
    return raw_text


def _sanitize_rel_filename(name: str, default_ext: str = ".yaml") -> str:
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in name.strip()).strip("._")
    if not safe:
        safe = f"item_{_mgr.secrets.token_hex(4)}"
    if not safe.endswith((".yaml", ".yml", ".txt", ".mrs", ".list")):
        safe += default_ext
    return safe


def build_safe_mihomo_config(
    raw_yaml_text: str,
    *,
    override_rules: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Preserve subscription routing behind the mandatory Taiwan policy."""
    candidate_text = _mgr._maybe_decode_base64_yaml(raw_yaml_text)
    try:
        parsed = _mgr.yaml.safe_load(candidate_text)
    except (_mgr.yaml.YAMLError, RecursionError):
        raise ValueError("订阅 YAML 格式错误") from None
    if not isinstance(parsed, dict):
        raise ValueError("配置内容不是有效的 FlClash / Clash Meta YAML 格式（顶层必须是字典）")

    raw_proxies = parsed.get("proxies") if isinstance(parsed.get("proxies"), list) else []
    raw_providers = parsed.get("proxy-providers") if isinstance(parsed.get("proxy-providers"), dict) else {}
    raw_groups = parsed.get("proxy-groups") if isinstance(parsed.get("proxy-groups"), list) else []
    raw_rule_providers = parsed.get("rule-providers") if isinstance(parsed.get("rule-providers"), dict) else {}
    raw_rules = parsed.get("rules") if isinstance(parsed.get("rules"), list) else []

    proxies: list[dict[str, Any]] = []
    names: list[str] = []
    seen: set[str] = set()
    for p in raw_proxies:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        if not name or not p.get("server") or not p.get("type"):
            continue
        if name in seen:
            continue
        seen.add(name)
        proxies.append({**p, "name": name})
        names.append(name)

    # Preserve FlClash `proxy-providers` cleanly confined under ./providers/
    safe_providers: dict[str, dict[str, Any]] = {}
    provider_names: list[str] = []
    for prov_name, prov_cfg in raw_providers.items():
        if not isinstance(prov_cfg, dict):
            continue
        pname = str(prov_name or "").strip()
        ptype = str(prov_cfg.get("type") or "http").strip().lower()
        purl = str(prov_cfg.get("url") or "").strip()
        if not pname:
            continue
        if ptype == "http" and not purl.startswith(("http://", "https://")):
            continue
        entry = dict(prov_cfg)
        entry["type"] = "http" if ptype == "http" else ptype
        entry["path"] = f"./providers/{_mgr._sanitize_rel_filename(pname)}"
        if "health-check" not in entry:
            entry["health-check"] = {
                "enable": True,
                "url": _mgr.DEFAULT_TEST_URL,
                "interval": 300,
            }
        safe_providers[pname] = entry
        provider_names.append(pname)

    if not proxies and not safe_providers:
        raise ValueError("订阅中未找到任何有效节点（proxies 与 proxy-providers 均为空）")

    # Preserve `rule-providers` confined under ./rule_providers/
    safe_rule_providers: dict[str, dict[str, Any]] = {}
    for rp_name, rp_cfg in raw_rule_providers.items():
        if not isinstance(rp_cfg, dict):
            continue
        rname = str(rp_name or "").strip()
        rtype = str(rp_cfg.get("type") or "http").strip().lower()
        rurl = str(rp_cfg.get("url") or "").strip()
        if not rname or (rtype == "http" and not rurl.startswith(("http://", "https://"))):
            continue
        fmt = str(rp_cfg.get("format") or "yaml").strip().lower()
        ext = ".mrs" if fmt == "mrs" else (".txt" if fmt == "text" else ".yaml")
        rp_entry = dict(rp_cfg)
        rp_entry["path"] = f"./rule_providers/{_mgr._sanitize_rel_filename(rname, ext)}"
        safe_rule_providers[rname] = rp_entry

    # Preserve subscription groups before applying the mandatory Taiwan policy.
    preserved_groups: list[dict[str, Any]] = []
    seen_groups: set[str] = set()
    valid_group_types = {"select", "url-test", "fallback", "load-balance", "relay"}
    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        gname = str(g.get("name") or "").strip()
        gtype = str(g.get("type") or "select").strip().lower()
        if not gname or gname in seen_groups or gtype not in valid_group_types:
            continue
        g_copy = dict(g)
        g_copy["name"] = gname
        g_copy["type"] = gtype
        has_proxies = isinstance(g_copy.get("proxies"), list) and len(g_copy["proxies"]) > 0
        has_use = isinstance(g_copy.get("use"), list) and len(g_copy["use"]) > 0
        has_inc = bool(g_copy.get("include-all") or g_copy.get("include-all-proxies") or g_copy.get("include-all-providers"))
        if not has_proxies and not has_use and not has_inc:
            if names:
                g_copy["proxies"] = list(names)
            elif provider_names:
                g_copy["use"] = list(provider_names)
            else:
                g_copy["proxies"] = ["DIRECT"]
        seen_groups.add(gname)
        preserved_groups.append(g_copy)

    if not preserved_groups:
        # Only synthesize standard FlClash groups when source YAML has bare `proxies:` without `proxy-groups:`
        select_group: dict[str, Any] = {
            "name": _mgr.DEFAULT_PROXY_GROUP,
            "type": "select",
            "proxies": [_mgr.DEFAULT_AUTO_GROUP, _mgr.DEFAULT_FALLBACK_GROUP, "DIRECT", *names],
        }
        auto_group: dict[str, Any] = {
            "name": _mgr.DEFAULT_AUTO_GROUP,
            "type": "url-test",
            "url": _mgr.DEFAULT_TEST_URL,
            "interval": 300,
            "tolerance": 50,
        }
        fallback_group: dict[str, Any] = {
            "name": _mgr.DEFAULT_FALLBACK_GROUP,
            "type": "fallback",
            "url": _mgr.DEFAULT_TEST_URL,
            "interval": 180,
        }
        if names:
            auto_group["proxies"] = list(names)
            fallback_group["proxies"] = list(names)
        if provider_names:
            select_group["use"] = list(provider_names)
            auto_group["use"] = list(provider_names)
            fallback_group["use"] = list(provider_names)
        preserved_groups = [select_group, auto_group, fallback_group]

    keywords = _mgr._region_keywords(db.get_store())
    primary_group_name, has_taiwan = _lock_groups(preserved_groups, proxies, keywords)

    # Preserve DNS from subscription safely (binding DNS listen strictly to 127.0.0.1 if enabled)
    raw_dns = parsed.get("dns") if isinstance(parsed.get("dns"), dict) else {}
    safe_dns: dict[str, Any] = {
        "enable": bool(raw_dns.get("enable", True)),
        "ipv6": False,
        "listen": "127.0.0.1:1053",
        "enhanced-mode": "redir-host",
        "nameserver": raw_dns.get("nameserver")
        if isinstance(raw_dns.get("nameserver"), list) and raw_dns.get("nameserver")
        else ["1.1.1.1", "8.8.8.8", "223.5.5.5"],
    }
    if isinstance(raw_dns.get("fallback"), list) and raw_dns["fallback"]:
        safe_dns["fallback"] = raw_dns["fallback"]

    safe_cfg: dict[str, Any] = {
        "mixed-port": _mgr.mihomo_proxy_port(),
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "unified-delay": bool(parsed.get("unified-delay", True)),
        "tcp-concurrent": bool(parsed.get("tcp-concurrent", True)),
        "find-process-mode": "off",
        "external-controller": "127.0.0.1:9090",
        "secret": _mgr.get_controller_secret(),
        "profile": {
            "store-selected": True,
            "store-fake-ip": False,
        },
        "dns": safe_dns,
        "proxies": proxies,
    }
    if isinstance(parsed.get("sniffer"), dict):
        safe_cfg["sniffer"] = parsed["sniffer"]
    if safe_providers:
        safe_cfg["proxy-providers"] = safe_providers
    safe_cfg["proxy-groups"] = preserved_groups
    if safe_rule_providers:
        safe_cfg["rule-providers"] = safe_rule_providers

    # Google routing outranks both overrides and subscription rules.
    custom_ov = override_rules if override_rules is not None else _mgr.load_override_rules()
    orig_rules = [str(r).strip() for r in raw_rules if isinstance(r, str) and str(r).strip()]
    # A migrated single profile can itself be an old generated config. Drop its
    # previous LAN prefix and obsolete Google domain targets before rebuilding.
    if orig_rules[:len(LAN_RULES)] == LAN_RULES:
        orig_rules = orig_rules[len(LAN_RULES):]
    orig_rules = [rule for rule in orig_rules if not _protected_domain_rule(rule)]
    if not any(r.upper().startswith("MATCH,") for r in orig_rules):
        orig_rules.append(f"MATCH,{primary_group_name}")

    locked = _google_rules(primary_group_name if has_taiwan else "REJECT")
    safe_cfg["rules"] = [*LAN_RULES, *locked, *custom_ov, *orig_rules]
    return safe_cfg, names


def default_direct_config() -> dict[str, Any]:
    return {
        "mixed-port": _mgr.mihomo_proxy_port(),
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "unified-delay": True,
        "external-controller": "127.0.0.1:9090",
        "secret": _mgr.get_controller_secret(),
        "proxies": [],
        "proxy-groups": [
            {"name": _mgr.DEFAULT_PROXY_GROUP, "type": "select", "proxies": ["DIRECT"]},
        ],
        "rules": [*_google_rules("REJECT"), f"MATCH,{_mgr.DEFAULT_PROXY_GROUP}"],
    }


def write_default_direct_config_if_missing() -> Path:
    """Allow local boot without a subscription, rejecting Google traffic."""
    cfg_path = _mgr.mihomo_config_path()
    if cfg_path.is_file():
        return cfg_path
    cfg_path.write_text(
        _mgr.yaml.safe_dump(default_direct_config(), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return cfg_path


async def _apply_selected_map(client: httpx.AsyncClient, selected_map: dict[str, str]) -> tuple[bool, str]:
    """Prefer a saved authorized leaf, otherwise use the common Taiwan priority."""
    from .runtime import apply_routes, fail_closed, read_routes, selector_routes, taiwan_candidates

    store = db.get_store()
    state = _mgr.sticky_state(store)
    state.set_egress_block("正在验证配置出口")
    try:
        keywords = _mgr._region_keywords(store)
        proxies, primary = await read_routes(client)
        candidates = taiwan_candidates(proxies, primary, keywords)
        saved = (selected_map.get(primary), store.get_setting("mihomo_selected_node", "").strip())
        node = next((n for n in saved if n in candidates), next(iter(candidates), "REJECT"))
        routes = selector_routes(proxies, node, keywords, primary=primary)
    except Exception as exc:
        return await fail_closed(client, state, f"无法确认台湾出口锁定：{str(exc)[:120]}")
    if primary not in routes:
        return await fail_closed(client, state, "无法确认台湾出口锁定")
    return await apply_routes(client, proxies, routes, state=state, keywords=keywords)


async def _write_and_reload_config(
    client: httpx.AsyncClient,
    safe_cfg: dict[str, Any],
    names: list[str],
    *,
    meta: dict[str, Any] | None = None,
    selected_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    state = _mgr.sticky_state(db.get_store())
    async with state.lock:
        return await reload_locked(client, state, safe_cfg, names, meta=meta, selected_map=selected_map)


async def reload_locked(client, state, safe_cfg, names, *, meta=None, selected_map=None):
    """Caller owns state.lock until the live rules, routes and connection flush are verified."""
    from .runtime import fail_closed, live_policy_matches

    state.set_config_block("正在重载配置并验证台湾出口")
    try:
        cfg_path = _mgr.mihomo_config_path()
        (_mgr.mihomo_dir() / "providers").mkdir(parents=True, exist_ok=True)
        (_mgr.mihomo_dir() / "rule_providers").mkdir(parents=True, exist_ok=True)
        tmp_path = cfg_path.with_suffix(".yaml.tmp")
        tmp_path.write_text(
            _mgr.yaml.safe_dump(safe_cfg, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        _mgr.os.replace(tmp_path, cfg_path)
        _mgr.clear_delay_cache()
        if meta is not None:
            _mgr._save_subscription_meta(meta)
    except Exception:
        state.set_config_block("配置写入失败，无法确认台湾出口锁定")
        await fail_closed(client, state, state.config_block_reason)
        raise

    try:
        flushed, detail = await _mgr.close_all_connections(client)
        if not flushed:
            raise ValueError(detail or "清理连接失败")
        r = await client.put(
            f"{_mgr.mihomo_controller_url()}/configs?force=true",
            headers=_mgr._mihomo_headers(),
            json={"path": str(cfg_path.resolve())},
            timeout=10.0,
        )
        if r.status_code not in (200, 204):
            reloaded, reload_msg = await fail_closed(client, state, f"热重载返回 HTTP {r.status_code}")
        elif not await live_policy_matches(client, safe_cfg, allow_reject=True):
            reloaded, reload_msg = await fail_closed(client, state, "重载后 Google 分流规则未生效")
        elif not safe_cfg.get("proxies") and not safe_cfg.get("proxy-providers"):
            # The empty profile rejects Google and has no Taiwan selector to replay.
            state.set_egress_block("尚未配置台湾出口")
            reloaded, reload_msg = True, "尚未配置台湾出口"
        else:
            state.set_config_block("")
            reloaded, reload_msg = await _mgr._apply_selected_map(client, selected_map or {})
            if reloaded:
                reload_msg = "FlClash 内核热重载成功"
    except Exception as exc:
        reloaded, reload_msg = await fail_closed(client, state, f"配置已保存，但热重载失败（{str(exc)[:100]}）")
    if not reloaded and state.config_block_reason:
        state.set_config_block(reload_msg or "热重载失败，需重新加载配置")
    elif reloaded and state.config_block_reason:
        state.set_config_block("")

    return {
        "ok": reloaded,
        "node_count": len(names),
        "group_count": len(safe_cfg.get("proxy-groups") or []),
        "rule_count": len(safe_cfg.get("rules") or []),
        "nodes": names,
        "provider_count": len(safe_cfg.get("proxy-providers") or {}),
        "config_path": str(cfg_path),
        "reloaded": reloaded,
        "reload_message": reload_msg,
        "subscription": _mgr._public_profile(meta or _mgr.load_subscription_meta()),
    }


def policy_prefix(config, keywords=None):
    """Derive the required routing prefix independently of the loaded rules."""
    if not config.get("proxies") and not config.get("proxy-providers"):
        return _google_rules("REJECT")
    groups = [dict(group) for group in config.get("proxy-groups", [])]
    if keywords is None:
        keywords = _mgr._region_keywords(db.get_store())
    primary, allowed = _lock_groups(groups, config.get("proxies", []), keywords)
    if groups != config.get("proxy-groups"):
        return []
    return [*LAN_RULES, *_google_rules(primary if allowed else "REJECT")]


def read_local_config():
    path = _mgr.mihomo_config_path()
    if not path.is_file():
        return None
    config = _mgr.yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not config:
        raise ValueError("台湾出口配置无效")
    return config


async def ensure_policy_locked(client, state, proxies, primary, *, keywords=None):
    """Only migrate older local selector layouts. Live rule drift must fail closed."""
    from .runtime import fail_closed, live_policy_matches

    if state.config_block_reason:
        return {"ok": False, "reload_message": state.config_block_reason}
    path = _mgr.mihomo_config_path()
    config = await _mgr.asyncio.to_thread(read_local_config)
    if await live_policy_matches(client, config, proxies=proxies, primary=primary, keywords=keywords):
        return None
    if config is None or policy_prefix(config, keywords) or state.decision != "block":
        _, reason = await fail_closed(client, state, "Google 台湾出口规则不匹配")
        return {"ok": False, "reload_message": reason}
    state.set_config_block("正在升级 Google 台湾出口规则")
    try:
        profiles = _mgr._load_profiles_store()
        active = profiles.get("active_profile_id")
        profile = next((p for p in profiles["profiles"] if p["id"] == active), {})
        source = _mgr._profile_yaml_path(active) if active else path
        if not source.is_file():
            source = path
        if not active and isinstance(config, dict) and config.get("proxies") == [] and not config.get("proxy-providers"):
            safe, names = default_direct_config(), []
        else:
            safe, names = await _mgr.asyncio.to_thread(
                _mgr.build_safe_mihomo_config, source.read_text(encoding="utf-8")
            )
    except Exception as exc:
        _, reason = await fail_closed(client, state, f"无法升级台湾出口配置：{exc}")
        state.set_config_block(reason)
        return {"ok": False, "reload_message": reason}
    return await reload_locked(client, state, safe, names, selected_map=profile.get("selected_map"))
