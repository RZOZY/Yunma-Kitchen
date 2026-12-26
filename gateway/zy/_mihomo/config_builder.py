"""Override rules, safe configuration generation and on-disk controller reloads."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from .. import mihomo_mgr as _mgr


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
    """Parse a FlClash / Clash Meta YAML config, preserving ALL proxy-groups & rules while hardening ports."""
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
        proxies.append(p)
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

    # 100% Preserve original FlClash `proxy-groups`!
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

    primary_group_name = preserved_groups[0]["name"]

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

    # Merge loopback protection + admin override rules + original subscription rules
    loopback_rules = [
        "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
        "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
        "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
        "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    ]
    custom_ov = override_rules if override_rules is not None else _mgr.load_override_rules()
    orig_rules = [str(r).strip() for r in raw_rules if isinstance(r, str) and str(r).strip()]
    if not orig_rules:
        orig_rules = [f"MATCH,{primary_group_name}"]
    elif not any(r.upper().startswith("MATCH,") for r in orig_rules):
        orig_rules.append(f"MATCH,{primary_group_name}")

    safe_cfg["rules"] = [*loopback_rules, *custom_ov, *orig_rules]
    return safe_cfg, names


def write_default_direct_config_if_missing() -> Path:
    """Create a minimal safe local-only FlClash/Mihomo config so core boots cleanly before import."""
    cfg_path = _mgr.mihomo_config_path()
    if cfg_path.is_file():
        return cfg_path
    minimal = {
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
        "rules": [f"MATCH,{_mgr.DEFAULT_PROXY_GROUP}"],
    }
    cfg_path.write_text(
        _mgr.yaml.safe_dump(minimal, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return cfg_path


async def _apply_selected_map(client: httpx.AsyncClient, selected_map: dict[str, str]) -> None:
    if not selected_map:
        return
    base = _mgr.mihomo_controller_url()
    hdrs = _mgr._mihomo_headers()
    for grp, node in selected_map.items():
        if not grp or not node:
            continue
        try:
            await client.put(
                f"{base}/proxies/{_mgr.quote(str(grp), safe='')}",
                headers=hdrs,
                json={"name": str(node)},
                timeout=3.0,
            )
        except Exception:
            pass


async def _write_and_reload_config(
    client: httpx.AsyncClient,
    safe_cfg: dict[str, Any],
    names: list[str],
    *,
    meta: dict[str, Any] | None = None,
    selected_map: dict[str, str] | None = None,
) -> dict[str, Any]:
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

    reloaded = False
    reload_msg = ""
    try:
        r = await client.put(
            f"{_mgr.mihomo_controller_url()}/configs?force=true",
            headers=_mgr._mihomo_headers(),
            json={"path": str(cfg_path.resolve())},
            timeout=10.0,
        )
        reloaded = r.status_code in (200, 204)
        reload_msg = "FlClash 内核热重载成功" if reloaded else f"热重载返回 HTTP {r.status_code}"
        if reloaded and selected_map:
            await _mgr._apply_selected_map(client, selected_map)
    except Exception as exc:
        reload_msg = f"配置已保存，但尚未连接到本机 FlClash 内核（{str(exc)[:100]}）"

    return {
        "ok": True,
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
