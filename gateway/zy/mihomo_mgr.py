"""Genuine Built-in FlClash (Clash Meta / Mihomo core) Engine & Telemetry Suite for Yunma-Kitchen.

Replicates desktop FlClash (``chen08209/FlClash``) capabilities on the VPS backend:
1. **Profiles Repository (多订阅 / 多配置内置仓库)**:
   - Stores multiple remote subscription URLs and local YAML profiles under ``<EGG_DATA_DIR>/mihomo/profiles/``.
   - Per-profile ``Subscription-Userinfo`` quota/expiry tracking, node/group/rule counts, auto-update intervals,
     raw YAML viewing/editing, and persistent per-group ``selected_map`` restoration on profile switch.
   - Automatically migrates any pre-existing single subscription (`config.yaml` / `subscription_meta.json`)
     into the multi-profile store with zero data loss.
2. **100% Native Proxy Groups & Rules Preservation (完整保留原订阅多策略组与分流规则)**:
   - Preserves ALL original ``proxy-groups`` (`select`, `url-test`, `fallback`, `load-balance`, `relay`),
     ``proxies``, ``proxy-providers``, ``rule-providers``, and ``rules`` from the user's FlClash subscription.
   - Supports custom override prepend rules (e.g., pinning ``anthropic.com`` / ``claude.ai`` to a dedicated
     static residential group/node for Claude Code OAuth anti-ban protection).
   - Hardens listener settings (`bind-address: 127.0.0.1`, `allow-lan: false`, `external-controller: 127.0.0.1:9090`,
     strips `tun` / LAN ports) so the VPS never exposes an open proxy and never hijacks SSH.
3. **Dashboard, Connections & Sticky Failover**:
   - Outbound mode hot-switching (`rule` / `global` / `direct`).
   - 60-point ring buffer of live upload/download speed (`bps`) & core memory (`bytes`) for waveform sparklines.
   - Real-time active connections table (`rule -> proxy-group -> landing node` chains, search, single/all close).
   - Region-filtered sticky node selection with AI Studio latency probes.
   - End-to-end AI target latency & exit IP/location probe (Google AI Studio, Anthropic/Claude, Discord, Cloudflare Trace).
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import socket
from collections import deque
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import quote, unquote

import httpx
import yaml

from .db import get_data_dir

DEFAULT_PROXY_GROUP = "PROXY"
LEGACY_PROXY_GROUP = "AI-PROXY"
DEFAULT_AUTO_GROUP = "AUTO"
DEFAULT_FALLBACK_GROUP = "FALLBACK"
DEFAULT_TEST_URL = "https://aistudio.google.com/generate_204"
DEFAULT_REGION_KEYWORDS = "TW|台湾"
STICKY_DELAY_MAX_MS = 1800
STICKY_FAIL_STREAK_THRESHOLD = 2
TEST_URL_PRESETS: dict[str, str] = {
    "aistudio": "https://aistudio.google.com/generate_204",
    "google": "https://www.gstatic.com/generate_204",
    "anthropic": "https://api.anthropic.com",
    "discord": "https://discord.com/api/v10/gateway",
    "cloudflare": "https://cp.cloudflare.com/generate_204",
}
FLCLASH_USER_AGENT = "FlClash/v0.8.88 clash-verge/v2.0.2 clash.meta/1.19.35 mihomo/1.19.35"
VALID_OUTBOUND_MODES = ("rule", "global", "direct")

_PROFILE_LOCK = threading.RLock()

_LAST_TRAFFIC_SAMPLE: dict[str, float | int] = {
    "ts": 0.0,
    "up_total": 0,
    "down_total": 0,
    "up_bps": 0,
    "down_bps": 0,
    "memory_bytes": 0,
}
_SPEED_HISTORY: deque[dict[str, int | float]] = deque(maxlen=60)


def mihomo_dir() -> Path:
    d = get_data_dir() / "mihomo"
    d.mkdir(parents=True, exist_ok=True)
    return d


def profiles_dir() -> Path:
    d = mihomo_dir() / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _profiles_index_path() -> Path:
    return profiles_dir() / "profiles.json"


def _profile_yaml_path(profile_id: str) -> Path:
    safe_id = "".join(ch for ch in profile_id if ch.isalnum() or ch in ("-", "_"))
    if not safe_id or safe_id != profile_id or len(safe_id) > 128 or PureWindowsPath(safe_id).is_reserved():
        raise ValueError("无效配置 ID")
    path = profiles_dir() / f"{safe_id}.yaml"
    if path.is_symlink() or path.resolve().parent != mihomo_dir().resolve() / "profiles":
        raise ValueError("无效配置路径")
    return path


def mihomo_config_path() -> Path:
    return mihomo_dir() / "config.yaml"


def _sub_meta_path() -> Path:
    return mihomo_dir() / "subscription_meta.json"


def _override_rules_path() -> Path:
    return mihomo_dir() / "override_rules.json"


def mihomo_controller_url() -> str:
    return os.getenv("MIHOMO_API_URL", "http://127.0.0.1:9090").rstrip("/")


def mihomo_proxy_port() -> int:
    try:
        return int(os.getenv("MIHOMO_MIXED_PORT", "7890"))
    except ValueError:
        return 7890


def get_controller_secret() -> str:
    env_sec = (os.getenv("MIHOMO_SECRET") or "").strip()
    if env_sec:
        return env_sec
    with _PROFILE_LOCK:
        sf = mihomo_dir() / ".controller_secret"
        if sf.is_symlink():
            raise ValueError("控制器密钥文件不能为链接")
        if sf.is_file():
            val = sf.read_text(encoding="utf-8").strip()
            if val:
                return val
        val = secrets.token_hex(32)
        fd = os.open(sf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(val)
        return val


def _mihomo_headers() -> dict[str, str]:
    sec = get_controller_secret()
    return {"Authorization": f"Bearer {sec}"} if sec else {}


def parse_subscription_userinfo(header_val: str | None) -> dict[str, Any]:
    """Parse standard Clash/FlClash ``Subscription-Userinfo`` response header."""
    raw = (header_val or "").strip()
    if not raw:
        return {}
    kv: dict[str, int] = {}
    for part in raw.replace(",", ";").split(";"):
        piece = part.strip()
        if "=" not in piece:
            continue
        k, v = piece.split("=", 1)
        k_clean = k.strip().lower()
        v_clean = v.strip()
        try:
            kv[k_clean] = int(float(v_clean))
        except ValueError:
            continue
    if not kv:
        return {}
    upload = max(0, kv.get("upload", 0))
    download = max(0, kv.get("download", 0))
    total = max(0, kv.get("total", 0))
    used = upload + download
    remaining = max(0, total - used) if total > 0 else -1
    expire = kv.get("expire", 0)
    return {
        "has_quota": total > 0 or used > 0,
        "upload": upload,
        "download": download,
        "used": used,
        "total": total,
        "remaining": remaining,
        "used_pct": round((used / total) * 100.0, 1) if total > 0 else None,
        "expire": expire if expire > 0 else None,
    }


def _save_subscription_meta(meta: dict[str, Any]) -> None:
    try:
        _sub_meta_path().write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def load_subscription_meta() -> dict[str, Any]:
    p = _sub_meta_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_override_rules() -> list[str]:
    """Load user-configured high-priority prepend rules (e.g. DOMAIN-SUFFIX,anthropic.com,StaticGroup)."""
    p = _override_rules_path()
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            return [str(r).strip() for r in data["rules"] if str(r).strip()]
    except Exception:
        pass
    return []


def save_override_rules(rules: list[str]) -> list[str]:
    cleaned = [str(r).strip() for r in (rules or []) if str(r).strip() and not str(r).strip().startswith("#")]
    if any(len(rule.splitlines()) != 1 or "\x00" in rule for rule in cleaned):
        raise ValueError("每条规则必须是单行文本")
    _override_rules_path().write_text(
        json.dumps({"rules": cleaned, "updated_at": time.time()}, ensure_ascii=False, indent=2),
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
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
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
        safe = f"item_{secrets.token_hex(4)}"
    if not safe.endswith((".yaml", ".yml", ".txt", ".mrs", ".list")):
        safe += default_ext
    return safe


def build_safe_mihomo_config(
    raw_yaml_text: str,
    *,
    override_rules: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Parse a FlClash / Clash Meta YAML config, preserving ALL proxy-groups & rules while hardening ports."""
    candidate_text = _maybe_decode_base64_yaml(raw_yaml_text)
    try:
        parsed = yaml.safe_load(candidate_text)
    except (yaml.YAMLError, RecursionError):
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
        entry["path"] = f"./providers/{_sanitize_rel_filename(pname)}"
        if "health-check" not in entry:
            entry["health-check"] = {
                "enable": True,
                "url": DEFAULT_TEST_URL,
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
        rp_entry["path"] = f"./rule_providers/{_sanitize_rel_filename(rname, ext)}"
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
            "name": DEFAULT_PROXY_GROUP,
            "type": "select",
            "proxies": [DEFAULT_AUTO_GROUP, DEFAULT_FALLBACK_GROUP, "DIRECT", *names],
        }
        auto_group: dict[str, Any] = {
            "name": DEFAULT_AUTO_GROUP,
            "type": "url-test",
            "url": DEFAULT_TEST_URL,
            "interval": 300,
            "tolerance": 50,
        }
        fallback_group: dict[str, Any] = {
            "name": DEFAULT_FALLBACK_GROUP,
            "type": "fallback",
            "url": DEFAULT_TEST_URL,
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
        "mixed-port": mihomo_proxy_port(),
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "unified-delay": bool(parsed.get("unified-delay", True)),
        "tcp-concurrent": bool(parsed.get("tcp-concurrent", True)),
        "find-process-mode": "off",
        "external-controller": "127.0.0.1:9090",
        "secret": get_controller_secret(),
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
    custom_ov = override_rules if override_rules is not None else load_override_rules()
    orig_rules = [str(r).strip() for r in raw_rules if isinstance(r, str) and str(r).strip()]
    if not orig_rules:
        orig_rules = [f"MATCH,{primary_group_name}"]
    elif not any(r.upper().startswith("MATCH,") for r in orig_rules):
        orig_rules.append(f"MATCH,{primary_group_name}")

    safe_cfg["rules"] = [*loopback_rules, *custom_ov, *orig_rules]
    return safe_cfg, names


def write_default_direct_config_if_missing() -> Path:
    """Create a minimal safe local-only FlClash/Mihomo config so core boots cleanly before import."""
    cfg_path = mihomo_config_path()
    if cfg_path.is_file():
        return cfg_path
    minimal = {
        "mixed-port": mihomo_proxy_port(),
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "unified-delay": True,
        "external-controller": "127.0.0.1:9090",
        "secret": get_controller_secret(),
        "proxies": [],
        "proxy-groups": [
            {"name": DEFAULT_PROXY_GROUP, "type": "select", "proxies": ["DIRECT"]},
        ],
        "rules": [f"MATCH,{DEFAULT_PROXY_GROUP}"],
    }
    cfg_path.write_text(
        yaml.safe_dump(minimal, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return cfg_path


# ==============================================================================
# Multi-Profile Repository (FlClash ProfilesView Parity)
# ==============================================================================


_CONFIG_CACHE_KEY: tuple[Path, int, int] | None = None
_CONFIG_SUMMARY: tuple[tuple[str, ...], int, int, int] = ((), 0, 0, 0)


def _config_summary(path: Path) -> tuple[tuple[str, ...], int, int, int]:
    """Cache order and legacy counts only, never the subscription's credential-bearing contents."""
    global _CONFIG_CACHE_KEY, _CONFIG_SUMMARY
    with _PROFILE_LOCK:
        try:
            stat = path.stat()
            key = (path, stat.st_mtime_ns, stat.st_size)
            if key != _CONFIG_CACHE_KEY:
                config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                if not isinstance(config, dict):
                    return (), 0, 0, 0
                names = tuple(str(g["name"]) for g in config.get("proxy-groups") or []
                              if isinstance(g, dict) and g.get("name"))
                _CONFIG_SUMMARY = (names, len(config.get("proxies") or []),
                                   len(config.get("proxy-providers") or {}), len(config.get("rules") or []))
                _CONFIG_CACHE_KEY = key
            return _CONFIG_SUMMARY
        except (OSError, yaml.YAMLError, ValueError, TypeError, RecursionError):
            return (), 0, 0, 0


def _load_profiles_store(legacy_url_hint: str = "") -> dict[str, Any]:
    """Load `profiles.json`, auto-migrating any legacy single-subscription config if needed."""
    with _PROFILE_LOCK:
        idx_path = _profiles_index_path()
        if idx_path.is_file():
            try:
                data = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("profiles"), list):
                    return data
            except Exception:
                pass

        store: dict[str, Any] = {"active_profile_id": "", "profiles": []}
        cfg_path = mihomo_config_path()
        legacy_meta = load_subscription_meta()
        legacy_url = (legacy_url_hint or str(legacy_meta.get("url") or "")).strip()
        if cfg_path.is_file():
            group_names, proxies_cnt, provs_cnt, rules_cnt = _config_summary(cfg_path)
            if proxies_cnt or provs_cnt or legacy_url:
                pid = f"prof_{secrets.token_hex(4)}"
                raw_text = cfg_path.read_text(encoding="utf-8")
                if raw_text:
                    _profile_yaml_path(pid).write_text(raw_text, encoding="utf-8")
                groups_cnt = len(group_names)
                title = (
                    str(legacy_meta.get("profile_title") or "").strip()
                    or ("默认机场订阅" if legacy_url else "本地导入配置")
                )
                prof_entry = {
                    "id": pid,
                    "name": title,
                    "type": "url" if legacy_url else "file",
                    "url": legacy_url,
                    "auto_update_minutes": 720 if legacy_url else 0,
                    "created_at": float(legacy_meta.get("updated_at") or time.time()),
                    "updated_at": float(legacy_meta.get("updated_at") or time.time()),
                    "node_count": proxies_cnt,
                    "group_count": groups_cnt,
                    "provider_count": provs_cnt,
                    "rule_count": rules_cnt,
                    "userinfo": {
                        k: legacy_meta[k]
                        for k in ("has_quota", "upload", "download", "used", "total", "remaining", "used_pct", "expire")
                        if k in legacy_meta
                    },
                    "selected_map": {},
                }
                store["active_profile_id"] = pid
                store["profiles"] = [prof_entry]
                _save_profiles_store(store)
        return store


def _save_profiles_store(store: dict[str, Any]) -> None:
    with _PROFILE_LOCK:
        idx_path = _profiles_index_path()
        tmp = idx_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, idx_path)


def _mask_sub_url(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = httpx.URL(url)
        if parsed.host and parsed.scheme in {"http", "https"}:
            return f"{parsed.scheme}://{parsed.netloc.decode('ascii')}/..."
    except (ValueError, httpx.InvalidURL):
        pass
    return "***"


def _public_profile(data: dict[str, Any]) -> dict[str, Any]:
    if "url" not in data:
        return data
    return {**data, "url": _mask_sub_url(str(data.get("url") or ""))}


def list_profiles(legacy_url_hint: str = "") -> dict[str, Any]:
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    active_id = str(store.get("active_profile_id") or "")
    items: list[dict[str, Any]] = []
    for p in store.get("profiles") or []:
        if not isinstance(p, dict):
            continue
        items.append(
            {
                **_public_profile(p),
                "active": p.get("id") == active_id,
                "url_masked": _mask_sub_url(str(p.get("url") or "")),
            }
        )
    return {
        "active_profile_id": active_id,
        "count": len(items),
        "override_rules": load_override_rules(),
        "profiles": items,
    }


def get_profile_raw_yaml(profile_id: str, legacy_url_hint: str = "") -> dict[str, Any]:
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
    if prof is None:
        raise ValueError(f"未找到配置 {profile_id}")
    ypath = _profile_yaml_path(profile_id)
    content = ypath.read_text(encoding="utf-8") if ypath.is_file() else ""
    return {"id": profile_id, "name": prof.get("name", ""), "type": prof.get("type", "file"), "yaml": content}


async def _apply_selected_map(client: httpx.AsyncClient, selected_map: dict[str, str]) -> None:
    if not selected_map:
        return
    base = mihomo_controller_url()
    hdrs = _mihomo_headers()
    for grp, node in selected_map.items():
        if not grp or not node:
            continue
        try:
            await client.put(
                f"{base}/proxies/{quote(str(grp), safe='')}",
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
    cfg_path = mihomo_config_path()
    (mihomo_dir() / "providers").mkdir(parents=True, exist_ok=True)
    (mihomo_dir() / "rule_providers").mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".yaml.tmp")
    tmp_path.write_text(
        yaml.safe_dump(safe_cfg, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    os.replace(tmp_path, cfg_path)
    clear_delay_cache()
    if meta is not None:
        _save_subscription_meta(meta)

    reloaded = False
    reload_msg = ""
    try:
        r = await client.put(
            f"{mihomo_controller_url()}/configs?force=true",
            headers=_mihomo_headers(),
            json={"path": str(cfg_path.resolve())},
            timeout=10.0,
        )
        reloaded = r.status_code in (200, 204)
        reload_msg = "FlClash 内核热重载成功" if reloaded else f"热重载返回 HTTP {r.status_code}"
        if reloaded and selected_map:
            await _apply_selected_map(client, selected_map)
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
        "subscription": _public_profile(meta or load_subscription_meta()),
    }


def _extract_profile_title(headers: httpx.Headers) -> str:
    title = (headers.get("profile-title") or "").strip()
    if title.lower().startswith("base64:"):
        b64 = title[7:].strip()
        pad = "=" * ((4 - len(b64) % 4) % 4)
        try:
            return base64.b64decode(b64 + pad).decode("utf-8").strip()
        except Exception:
            pass
    if title:
        return title
    cd = headers.get("content-disposition") or ""
    if "filename*=" in cd.lower():
        part = cd.split("filename*=", 1)[1].split(";", 1)[0].strip().strip('"')
        if "''" in part:
            return unquote(part.split("''", 1)[1])
    elif "filename=" in cd.lower():
        part = cd.split("filename=", 1)[1].split(";", 1)[0].strip().strip('"')
        if part:
            return unquote(part)
    return ""


_SUBSCRIPTION_LIMIT = 8 * 1024**2


def _public_subscription_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified
            and not getattr(ip, "is_site_local", False))


def _validate_subscription_url(url: httpx.URL) -> None:
    if (url.scheme not in {"http", "https"} or not url.host or url.userinfo
            or "%" in url.host or url.host.rstrip(".").lower().endswith((".localhost", ".local"))
            or url.host.rstrip(".").lower() == "localhost"):
        raise ValueError("订阅链接必须为公网 HTTP(S) 地址")
    host = url.host.rstrip(".")
    if not host or "\\" in host or url.port == 0:
        raise ValueError("无效订阅地址")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        return  # DNS names are resolved and pinned by the production fetcher.
    if not _public_subscription_ip(literal):
        raise ValueError("订阅目标必须为公网地址")


async def _subscription_address(url: httpx.URL) -> str:
    _validate_subscription_url(url)
    records = await asyncio.get_running_loop().getaddrinfo(
        url.raw_host.decode("ascii"), url.port or (443 if url.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    addresses = [ipaddress.ip_address(row[4][0]) for row in records]
    if not addresses or not all(map(_public_subscription_ip, addresses)):
        raise ValueError("订阅目标必须为公网地址")
    return str(next((ip for ip in addresses if ip.version == 4), addresses[0]))


async def _fetch_subscription(raw_url: str) -> httpx.Response:
    # Resolve each hop once. Keep the original Host and TLS identity on the pinned connection.
    try:
        url = httpx.URL(raw_url)
        for _ in range(6):
            address = await _subscription_address(url)
            headers = {
                "Host": url.netloc.decode("ascii"),
                "User-Agent": FLCLASH_USER_AGENT,
                "Accept": "application/x-yaml, text/yaml, text/plain, */*",
                "Accept-Encoding": "identity",
            }
            async with httpx.AsyncClient(trust_env=False, timeout=25.0) as fetcher:
                async with fetcher.stream(
                    "GET", url.copy_with(host=address), headers=headers,
                    extensions={"sni_hostname": url.raw_host.decode("ascii")},
                    follow_redirects=False,
                ) as response:
                    if response.has_redirect_location:
                        target = url.join(response.headers["location"])
                        if url.scheme == "https" and target.scheme != "https":
                            raise ValueError("订阅重定向不能降级到 HTTP")
                        url = target
                        continue
                    if response.status_code != 200:
                        raise ValueError(f"拉取订阅失败（HTTP {response.status_code}）")
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > _SUBSCRIPTION_LIMIT:
                            raise ValueError("订阅文件超过 8 MiB")
                        content.extend(chunk)
                    return httpx.Response(
                        200, content=bytes(content),
                        headers={k: v for k, v in response.headers.items() if k != "content-encoding"},
                    )
    except (httpx.HTTPError, httpx.InvalidURL, OSError, UnicodeError):
        raise ValueError("拉取订阅失败，请检查链接与网络") from None
    raise ValueError("订阅重定向次数过多")


async def save_url_profile(
    client: httpx.AsyncClient,
    subscription_url: str,
    *,
    name: str = "",
    profile_id: str | None = None,
    auto_update_minutes: int = 720,
    activate: bool = True,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    """Fetch a remote FlClash subscription URL, persist it into Profiles store, and optionally activate."""
    url = (subscription_url or "").strip()
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)

    existing = None
    if profile_id:
        existing = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
        if existing and (not url or url.startswith("***") or "..." in url):
            url = str(existing.get("url") or "").strip()
    elif url:
        existing = next((p for p in store["profiles"] if str(p.get("url") or "").strip() == url), None)

    if not url.startswith(("http://", "https://")):
        raise ValueError("订阅链接必须以 http:// 或 https:// 开头")

    try:
        _validate_subscription_url(httpx.URL(url))
        if isinstance(client, httpx.AsyncClient):
            resp = await asyncio.wait_for(_fetch_subscription(url), timeout=30.0)
        else:
            # Injected offline controllers supply a complete response without DNS.
            resp = await client.get(
                url,
                headers={"User-Agent": FLCLASH_USER_AGENT,
                         "Accept": "application/x-yaml, text/yaml, text/plain, */*"},
                follow_redirects=False,
                timeout=25.0,
            )
            if resp.status_code != 200:
                raise ValueError(f"拉取订阅失败（HTTP {resp.status_code}）")
            content = getattr(resp, "content", None)
            if not isinstance(content, (bytes, bytearray)):
                content = resp.text.encode("utf-8")
            if len(content) > _SUBSCRIPTION_LIMIT:
                raise ValueError("订阅文件超过 8 MiB")
    except httpx.InvalidURL:
        raise ValueError("无效订阅地址") from None
    except asyncio.TimeoutError:
        raise ValueError("拉取订阅超时") from None

    decoded_yaml = _maybe_decode_base64_yaml(resp.text)
    safe_cfg, names = build_safe_mihomo_config(decoded_yaml)
    userinfo = parse_subscription_userinfo(
        resp.headers.get("subscription-userinfo") or resp.headers.get("Subscription-Userinfo")
    )
    header_title = _extract_profile_title(resp.headers)
    now = time.time()

    pid = str(existing["id"]) if existing else f"prof_{secrets.token_hex(4)}"
    final_name = (
        name.strip()
        or (str(existing.get("name") or "").strip() if existing else "")
        or header_title
        or f"订阅配置 #{len(store['profiles']) + 1}"
    )
    _profile_yaml_path(pid).write_text(decoded_yaml, encoding="utf-8")

    selected_map = dict(existing.get("selected_map") or {}) if existing else {}
    entry: dict[str, Any] = {
        "id": pid,
        "name": final_name,
        "type": "url",
        "url": url,
        "auto_update_minutes": max(0, int(auto_update_minutes)),
        "created_at": float(existing.get("created_at") or now) if existing else now,
        "updated_at": now,
        "node_count": len(names),
        "group_count": len(safe_cfg.get("proxy-groups") or []),
        "provider_count": len(safe_cfg.get("proxy-providers") or {}),
        "rule_count": len(safe_cfg.get("rules") or []),
        "userinfo": userinfo,
        "selected_map": selected_map,
    }

    with _PROFILE_LOCK:
        replaced = False
        for idx, item in enumerate(store["profiles"]):
            if item.get("id") == pid:
                store["profiles"][idx] = entry
                replaced = True
                break
        if not replaced:
            store["profiles"].append(entry)
        if activate or not store.get("active_profile_id"):
            store["active_profile_id"] = pid
        _save_profiles_store(store)

    is_active = store.get("active_profile_id") == pid
    reload_res: dict[str, Any] = {}
    if is_active:
        meta = {
            "profile_id": pid,
            "source": "url",
            "url": url,
            "profile_title": final_name,
            "updated_at": now,
            **userinfo,
        }
        reload_res = await _write_and_reload_config(
            client, safe_cfg, names, meta=meta, selected_map=selected_map
        )

    return {
        "ok": True,
        "profile": {**_public_profile(entry), "active": is_active, "url_masked": _mask_sub_url(url)},
        "profiles": list_profiles(),
        **reload_res,
    }


async def save_yaml_profile(
    client: httpx.AsyncClient,
    raw_yaml_text: str,
    *,
    name: str = "FlClash 本地配置",
    profile_id: str | None = None,
    activate: bool = True,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    """Create or update a local YAML profile in the FlClash Profiles repository."""
    text = (raw_yaml_text or "").strip()
    if not text:
        raise ValueError("YAML 配置内容不能为空")
    decoded_yaml = _maybe_decode_base64_yaml(text)
    safe_cfg, names = build_safe_mihomo_config(decoded_yaml)
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    existing = (
        next((p for p in store["profiles"] if p.get("id") == profile_id), None)
        if profile_id
        else None
    )
    now = time.time()
    pid = str(existing["id"]) if existing else f"prof_{secrets.token_hex(4)}"
    final_name = (
        name.strip()
        or (str(existing.get("name") or "").strip() if existing else "")
        or f"本地 YAML #{len(store['profiles']) + 1}"
    )
    _profile_yaml_path(pid).write_text(decoded_yaml, encoding="utf-8")
    selected_map = dict(existing.get("selected_map") or {}) if existing else {}
    entry: dict[str, Any] = {
        "id": pid,
        "name": final_name,
        "type": str(existing.get("type") or "file") if existing else "file",
        "url": str(existing.get("url") or "") if existing else "",
        "auto_update_minutes": int(existing.get("auto_update_minutes") or 0) if existing else 0,
        "created_at": float(existing.get("created_at") or now) if existing else now,
        "updated_at": now,
        "node_count": len(names),
        "group_count": len(safe_cfg.get("proxy-groups") or []),
        "provider_count": len(safe_cfg.get("proxy-providers") or {}),
        "rule_count": len(safe_cfg.get("rules") or []),
        "userinfo": dict(existing.get("userinfo") or {}) if existing else {},
        "selected_map": selected_map,
    }
    with _PROFILE_LOCK:
        replaced = False
        for idx, item in enumerate(store["profiles"]):
            if item.get("id") == pid:
                store["profiles"][idx] = entry
                replaced = True
                break
        if not replaced:
            store["profiles"].append(entry)
        if activate or not store.get("active_profile_id"):
            store["active_profile_id"] = pid
        _save_profiles_store(store)

    is_active = store.get("active_profile_id") == pid
    reload_res: dict[str, Any] = {}
    if is_active:
        meta = {
            "profile_id": pid,
            "source": entry["type"],
            "profile_title": final_name,
            "updated_at": now,
            **(entry["userinfo"] or {}),
        }
        reload_res = await _write_and_reload_config(
            client, safe_cfg, names, meta=meta, selected_map=selected_map
        )
    return {
        "ok": True,
        "profile": {**_public_profile(entry), "active": is_active, "url_masked": _mask_sub_url(entry["url"])},
        "profiles": list_profiles(),
        **reload_res,
    }


async def activate_profile(
    client: httpx.AsyncClient,
    profile_id: str,
    *,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    """Switch active FlClash profile, hot-reload core, and replay its saved per-group selections."""
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
    if prof is None:
        raise ValueError(f"未找到配置 {profile_id}")
    ypath = _profile_yaml_path(profile_id)
    if not ypath.is_file():
        if prof.get("type") == "url" and prof.get("url"):
            return await save_url_profile(
                client,
                str(prof["url"]),
                name=str(prof.get("name") or ""),
                profile_id=profile_id,
                auto_update_minutes=int(prof.get("auto_update_minutes") or 720),
                activate=True,
            )
        raise ValueError("该配置的本地 YAML 文件缺失，请重新更新或导入")

    raw_yaml = ypath.read_text(encoding="utf-8")
    safe_cfg, names = build_safe_mihomo_config(raw_yaml)
    with _PROFILE_LOCK:
        store["active_profile_id"] = profile_id
        prof["node_count"] = len(names)
        prof["group_count"] = len(safe_cfg.get("proxy-groups") or [])
        prof["rule_count"] = len(safe_cfg.get("rules") or [])
        _save_profiles_store(store)

    meta = {
        "profile_id": profile_id,
        "source": prof.get("type", "file"),
        "url": prof.get("url", ""),
        "profile_title": prof.get("name", ""),
        "updated_at": prof.get("updated_at", time.time()),
        **(prof.get("userinfo") or {}),
    }
    reload_res = await _write_and_reload_config(
        client,
        safe_cfg,
        names,
        meta=meta,
        selected_map=dict(prof.get("selected_map") or {}),
    )
    return {"ok": True, "active_profile_id": profile_id, "profiles": list_profiles(), **reload_res}


async def refresh_profile(
    client: httpx.AsyncClient,
    profile_id: str,
    *,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
    if prof is None:
        raise ValueError(f"未找到配置 {profile_id}")
    if prof.get("type") != "url" or not str(prof.get("url") or "").strip():
        raise ValueError("本地 YAML 配置没有远程订阅 URL，请直接编辑 YAML")
    is_active = store.get("active_profile_id") == profile_id
    return await save_url_profile(
        client,
        str(prof["url"]),
        name=str(prof.get("name") or ""),
        profile_id=profile_id,
        auto_update_minutes=int(prof.get("auto_update_minutes") or 720),
        activate=is_active,
    )


async def refresh_all_profiles(client: httpx.AsyncClient, *, legacy_url_hint: str = "") -> dict[str, Any]:
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    url_profs = [p for p in store["profiles"] if p.get("type") == "url" and str(p.get("url") or "").strip()]
    updated = 0
    errors: list[str] = []
    for p in url_profs:
        try:
            await refresh_profile(client, str(p["id"]))
            updated += 1
        except Exception as exc:
            errors.append(f"{p.get('name')}: {exc}")
    return {
        "ok": len(errors) == 0,
        "updated_count": updated,
        "errors": errors,
        "profiles": list_profiles(),
    }


async def update_profile_metadata(
    profile_id: str,
    *,
    name: str | None = None,
    url: str | None = None,
    auto_update_minutes: int | None = None,
) -> dict[str, Any]:
    if url and url.strip() and not url.startswith("***") and "..." not in url:
        try:
            await asyncio.wait_for(_subscription_address(httpx.URL(url.strip())), timeout=10)
        except (httpx.InvalidURL, OSError):
            raise ValueError("无效订阅地址") from None
    with _PROFILE_LOCK:
        store = _load_profiles_store()
        prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
        if prof is None:
            raise ValueError(f"未找到配置 {profile_id}")
        if name is not None and name.strip():
            prof["name"] = name.strip()
        if url is not None and url.strip() and not url.startswith("***") and "..." not in url:
            if not url.strip().startswith(("http://", "https://")):
                raise ValueError("订阅链接必须以 http:// 或 https:// 开头")
            prof["url"] = url.strip()
            prof["type"] = "url"
        if auto_update_minutes is not None:
            prof["auto_update_minutes"] = max(0, int(auto_update_minutes))
        _save_profiles_store(store)
    return {"ok": True, "profiles": list_profiles()}


async def delete_profile(client: httpx.AsyncClient, profile_id: str) -> dict[str, Any]:
    store = _load_profiles_store()
    with _PROFILE_LOCK:
        before = len(store["profiles"])
        store["profiles"] = [p for p in store["profiles"] if p.get("id") != profile_id]
        if len(store["profiles"]) == before:
            raise ValueError(f"未找到配置 {profile_id}")
        ypath = _profile_yaml_path(profile_id)
        if ypath.is_file():
            try:
                ypath.unlink()
            except OSError:
                pass
        was_active = store.get("active_profile_id") == profile_id
        next_active = str(store["profiles"][0]["id"]) if (was_active and store["profiles"]) else ""
        if was_active:
            store["active_profile_id"] = next_active
        _save_profiles_store(store)

    if was_active:
        if next_active:
            await activate_profile(client, next_active)
        else:
            clear_delay_cache()
            # Reset to clean direct config
            cfg_path = mihomo_config_path()
            if cfg_path.is_file():
                try:
                    cfg_path.unlink()
                except OSError:
                    pass
            write_default_direct_config_if_missing()
            _save_subscription_meta({})
            try:
                await client.put(
                    f"{mihomo_controller_url()}/configs?force=true",
                    headers=_mihomo_headers(),
                    json={"path": str(cfg_path.resolve())},
                    timeout=5.0,
                )
            except Exception:
                pass
    return {"ok": True, "profiles": list_profiles()}


async def update_override_rules_and_reload(
    client: httpx.AsyncClient,
    rules: list[str],
    *,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    saved = save_override_rules(rules)
    store = _load_profiles_store(legacy_url_hint=legacy_url_hint)
    active_id = str(store.get("active_profile_id") or "")
    reload_res: dict[str, Any] = {}
    if active_id:
        reload_res = await activate_profile(client, active_id)
    return {"ok": True, "override_rules": saved, **reload_res}


# Backward-compatible wrappers for single-URL / YAML callers
async def import_subscription(
    client: httpx.AsyncClient,
    subscription_url: str,
    *,
    name: str = "",
    profile_id: str | None = None,
) -> dict[str, Any]:
    return await save_url_profile(
        client,
        subscription_url,
        name=name,
        profile_id=profile_id,
        activate=True,
    )


async def import_yaml_text(
    client: httpx.AsyncClient,
    raw_yaml_text: str,
    *,
    profile_title: str = "FlClash 本地导入配置",
    profile_id: str | None = None,
) -> dict[str, Any]:
    return await save_yaml_profile(
        client,
        raw_yaml_text,
        name=profile_title,
        profile_id=profile_id,
        activate=True,
    )


# ==============================================================================
# Live Mihomo Status, Multi-Group Proxies, Mode Switch, Connections & Logs
# ==============================================================================


_GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay"}
_BUILTIN_NON_LEAF = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL"}
_INFO_NODE = re.compile(
    r"剩余流量|剩餘流量|流量剩余|到期|套餐|官网|官網|重置|过期|過期|expire|expiry|traffic|reset|quota",
    re.IGNORECASE,
)


def match_region_keywords(node_name: str, keywords_expr: str) -> bool:
    name, expr = node_name.strip(), keywords_expr.strip()
    if not name or not expr or name.upper() in _BUILTIN_NON_LEAF or _INFO_NODE.search(name):
        return False
    try:
        return re.search(expr, name, re.IGNORECASE) is not None
    except (re.error, OverflowError, RecursionError):
        return any(part.strip().casefold() in name.casefold() for part in expr.split("|") if part.strip())


async def _ordered_group_names(proxies: dict[str, Any], *, global_mode: bool = False) -> list[str]:
    config_names, *_ = await asyncio.to_thread(_config_summary, mihomo_config_path())
    names = [name for name in config_names if name in proxies]
    for name, info in proxies.items():
        if (isinstance(info, dict) and info.get("type") in _GROUP_TYPES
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
        try:
            cfg = await client.get(f"{mihomo_controller_url()}/configs", headers=_mihomo_headers(), timeout=2.0)
            global_mode = cfg.status_code == 200 and str(cfg.json().get("mode")).lower() == "global"
        except (httpx.HTTPError, TimeoutError, ValueError, AttributeError):
            pass
    names = await _ordered_group_names(proxies, global_mode=global_mode)
    return _primary_group_name(proxies, names)


def _candidate_names(nodes: list[dict[str, Any]], keywords: str) -> list[str]:
    return list(dict.fromkeys(
        node["name"] for node in nodes
        if not node.get("is_group") and node.get("type") not in _GROUP_TYPES
        and match_region_keywords(node["name"], keywords)
    ))


def _region_keywords(store: Any) -> str:
    return store.get_setting("mihomo_region_allow_keywords", DEFAULT_REGION_KEYWORDS).strip() or DEFAULT_REGION_KEYWORDS


def build_sticky_policy_snapshot(status_dict: dict[str, Any], store: Any) -> dict[str, Any]:
    nodes = status_dict.get("nodes") or []
    active = status_dict.get("active_node") or ""
    if not nodes and status_dict.get("groups"):
        groups = {group["name"]: group for group in status_dict["groups"]}
        primary = status_dict.get("primary_group") or _primary_group_name(groups, list(groups))
        group = groups.get(primary, {})
        nodes = group.get("candidates") or []
        active = group.get("now") or active
    keywords = _region_keywords(store) if store is not None else DEFAULT_REGION_KEYWORDS
    candidates = _candidate_names(nodes, keywords)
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


_DELAY_CACHE: dict[str, tuple[float, int]] = {}
_DELAY_GENERATION = 0


def clear_delay_cache() -> None:
    global _DELAY_GENERATION
    with _PROFILE_LOCK:
        _DELAY_GENERATION += 1
        _DELAY_CACHE.clear()


def _cached_delays() -> dict[str, int]:
    cutoff = time.time() - 600
    with _PROFILE_LOCK:
        for name in [name for name, (ts, _) in _DELAY_CACHE.items() if ts <= cutoff]:
            del _DELAY_CACHE[name]
        return {name: value for name, (_, value) in _DELAY_CACHE.items()}


def record_delay_cache(delays: dict[str, int]) -> None:
    now = time.time()
    with _PROFILE_LOCK:
        _DELAY_CACHE.update({name: (now, delay) for name, delay in delays.items()
                             if delay > 0 or delay == -1})


def merge_delay_cache(delays: dict[str, int]) -> None:
    if not isinstance(delays, dict) or len(delays) > 300 or any(
        not isinstance(k, str) or not k or len(k) > 512 or type(v) is not int
        or not (v == -1 or 0 < v <= 2**31-1) for k, v in delays.items()
    ):
        raise ValueError("Invalid delay map")
    record_delay_cache(delays)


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
    result = await _read_mihomo_status(client, legacy_url_hint=legacy_url_hint)
    result["sticky_policy"] = build_sticky_policy_snapshot(result, store)
    return result


async def _read_mihomo_status(client: httpx.AsyncClient, *, legacy_url_hint: str) -> dict[str, Any]:
    """Query live FlClash/Mihomo controller for mode, all proxy-groups, delays, profiles, and waveform telemetry."""
    base = mihomo_controller_url()
    hdrs = _mihomo_headers()
    profs = await asyncio.to_thread(list_profiles, legacy_url_hint=legacy_url_hint)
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
        else load_subscription_meta()
    )

    result: dict[str, Any] = {
        "engine": "FlClash (Mihomo Meta)",
        "reachable": False,
        "version": "",
        "mode": "rule",
        "log_level": "info",
        "controller": base,
        "proxy_url": f"http://127.0.0.1:{mihomo_proxy_port()}",
        "primary_group": "",
        "active_node": "",
        "auto_resolved_node": "",
        "fallback_resolved_node": "",
        "groups": [],
        "nodes": [],
        "subscription": _public_profile(sub_meta),
        "profiles": profs,
        "test_url_presets": TEST_URL_PRESETS,
        "traffic": {
            "up_bps": int(_LAST_TRAFFIC_SAMPLE["up_bps"]),
            "down_bps": int(_LAST_TRAFFIC_SAMPLE["down_bps"]),
            "up_total": int(_LAST_TRAFFIC_SAMPLE["up_total"]),
            "down_total": int(_LAST_TRAFFIC_SAMPLE["down_total"]),
            "active_connections": 0,
            "memory_bytes": int(_LAST_TRAFFIC_SAMPLE["memory_bytes"]),
        },
        "speed_history": list(_SPEED_HISTORY),
        "config_exists": mihomo_config_path().is_file(),
        "error": "",
    }
    try:
        r_prox, r_ver, r_conn, r_cfg = await asyncio.gather(
            client.get(f"{base}/proxies", headers=hdrs, timeout=2.5),
            client.get(f"{base}/version", headers=hdrs, timeout=2.0),
            client.get(f"{base}/connections", headers=hdrs, timeout=2.0),
            client.get(f"{base}/configs", headers=hdrs, timeout=2.0),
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
            now = time.time()
            prev_ts = float(_LAST_TRAFFIC_SAMPLE["ts"] or 0.0)
            dt = now - prev_ts
            if prev_ts > 0 and 0.2 <= dt <= 30.0 and up_tot >= int(_LAST_TRAFFIC_SAMPLE["up_total"]):
                up_bps = max(0, int((up_tot - int(_LAST_TRAFFIC_SAMPLE["up_total"])) / dt))
                down_bps = max(0, int((down_tot - int(_LAST_TRAFFIC_SAMPLE["down_total"])) / dt))
            else:
                up_bps = int(_LAST_TRAFFIC_SAMPLE["up_bps"]) if dt < 0.2 else 0
                down_bps = int(_LAST_TRAFFIC_SAMPLE["down_bps"]) if dt < 0.2 else 0
            if dt >= 0.4 or not _SPEED_HISTORY:
                _LAST_TRAFFIC_SAMPLE.update(
                    {
                        "ts": now,
                        "up_total": up_tot,
                        "down_total": down_tot,
                        "up_bps": up_bps,
                        "down_bps": down_bps,
                        "memory_bytes": mem_b,
                    }
                )
                _SPEED_HISTORY.append(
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
            result["speed_history"] = list(_SPEED_HISTORY)

        proxies: dict[str, Any] = (r_prox.json() or {}).get("proxies") or {}

        ordered_group_names = await _ordered_group_names(proxies, global_mode=result["mode"] == "global")
        cached = _cached_delays()

        groups_out: list[dict[str, Any]] = []
        for gname in ordered_group_names:
            ginfo = proxies.get(gname) or {}
            gtype = str(ginfo.get("type") or "Selector")
            gnow = str(ginfo.get("now") or "")
            gall = [str(x) for x in (ginfo.get("all") or [])]
            resolved_leaf, resolved_delay = _resolve_leaf(proxies, gnow, cached) if gnow else ("", 0)
            cands: list[dict[str, Any]] = []
            for cname in gall:
                cinfo = proxies.get(cname) or {}
                ctype = str(cinfo.get("type") or "")
                cnow = str(cinfo.get("now") or "")
                _, cdelay = _resolve_leaf(proxies, cname, cached)
                cands.append(
                    {
                        "name": cname,
                        "type": ctype,
                        "is_group": ctype in _GROUP_TYPES,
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
                    "test_url": str(ginfo.get("testUrl") or DEFAULT_TEST_URL),
                    "total": len(cands),
                    "candidates": cands,
                }
            )

        result["groups"] = groups_out

        # Populate primary group & backwards-compatible flat fields
        primary_name = _primary_group_name(proxies, ordered_group_names)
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
    except Exception as exc:
        result["error"] = str(exc)[:120]
    return result


async def select_mihomo_node(
    client: httpx.AsyncClient,
    node_name: str,
    *,
    group_name: str | None = None,
) -> tuple[bool, str]:
    """Select an outbound node inside any FlClash Selector proxy-group and persist to active profile."""
    base = mihomo_controller_url()
    hdrs = _mihomo_headers()
    target_group = (group_name or "").strip()
    if not target_group:
        # Auto-detect primary Selector group from live core
        try:
            r_p = await client.get(f"{base}/proxies", headers=hdrs, timeout=2.5)
            if r_p.status_code == 200:
                proxies = (r_p.json() or {}).get("proxies") or {}
                target_group = await _live_primary_group(client, proxies)
        except Exception:
            pass
    if not target_group:
        target_group = DEFAULT_PROXY_GROUP

    try:
        r = await client.put(
            f"{base}/proxies/{quote(target_group, safe='')}",
            headers=hdrs,
            json={"name": node_name},
            timeout=5.0,
        )
        if r.status_code in (200, 204):
            # Save into active profile's `selected_map`
            store = _load_profiles_store()
            active_id = store.get("active_profile_id")
            if active_id:
                with _PROFILE_LOCK:
                    prof = next((p for p in store["profiles"] if p.get("id") == active_id), None)
                    if prof is not None:
                        smap = dict(prof.get("selected_map") or {})
                        smap[target_group] = node_name
                        prof["selected_map"] = smap
                        _save_profiles_store(store)
            return True, f"策略组「{target_group}」已切换至：{node_name}"
        return False, f"切换失败（HTTP {r.status_code}）: {r.text[:120]}"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


async def set_outbound_mode(client: httpx.AsyncClient, mode: str) -> tuple[bool, str]:
    """Hot-switch FlClash outbound mode between ``rule``, ``global``, and ``direct``."""
    clean = (mode or "").strip().lower()
    if clean not in VALID_OUTBOUND_MODES:
        return False, f"不支持的出站模式: {mode}（仅支持 rule / global / direct）"
    base = mihomo_controller_url()
    try:
        r = await client.patch(
            f"{base}/configs",
            headers=_mihomo_headers(),
            json={"mode": clean},
            timeout=5.0,
        )
        if r.status_code in (200, 204):
            labels = {"rule": "规则 (Rule)", "global": "全局 (Global)", "direct": "直连 (Direct)"}
            return True, f"已切换出站模式为：{labels[clean]}"
        return False, f"切换出站模式失败（HTTP {r.status_code}）"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


async def get_active_connections(client: httpx.AsyncClient, *, search: str = "") -> dict[str, Any]:
    """Return active Mihomo connections with full `rule -> group -> node` routing chains."""
    base = mihomo_controller_url()
    q = (search or "").strip().lower()
    try:
        r = await client.get(f"{base}/connections", headers=_mihomo_headers(), timeout=3.0)
        if r.status_code != 200:
            return {"ok": False, "connections": [], "error": f"HTTP {r.status_code}"}
        data = r.json() or {}
        raw_conns = data.get("connections") or []
        now_ts = time.time()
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
    base = mihomo_controller_url()
    try:
        r = await client.delete(
            f"{base}/connections/{quote(cid, safe='')}",
            headers=_mihomo_headers(),
            timeout=4.0,
        )
        if r.status_code in (200, 204):
            return True, "已断开指定连接"
        return False, f"断开连接返回 HTTP {r.status_code}"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


async def close_all_connections(client: httpx.AsyncClient) -> tuple[bool, str]:
    """Flush active proxy connections so newly selected FlClash node takes effect immediately."""
    base = mihomo_controller_url()
    try:
        r = await client.delete(f"{base}/connections", headers=_mihomo_headers(), timeout=5.0)
        if r.status_code in (200, 204):
            return True, "已清理全部活跃连接，新请求将立即按最新策略路由"
        return False, f"清理连接返回 HTTP {r.status_code}"
    except Exception as exc:
        return False, f"连接 FlClash 内核失败: {exc}"


def _delay_targets(proxies: dict, group_name: str | None, node_names: list[str] | None) -> list[str]:
    """Expand nested groups, including providers whose leaves appear only in 'all'."""
    groups = {k for k, v in proxies.items() if v.get("type") in _GROUP_TYPES}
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
        elif name not in _BUILTIN_NON_LEAF:
            leaves.append(name)
    return leaves


async def test_nodes_delay(
    client: httpx.AsyncClient,
    node_names: list[str] | None = None,
    *,
    group_name: str | None = None,
    test_url: str = DEFAULT_TEST_URL,
    timeout_ms: int = 2200,
    group_delays: dict[str, int] | None = None,
) -> dict[str, int]:
    """Return measured leaves only. Resolve group selections from the same discovery response."""
    base = mihomo_controller_url()
    headers = _mihomo_headers()
    resolved_url = TEST_URL_PRESETS.get(test_url.strip().lower(), test_url.strip()) or DEFAULT_TEST_URL
    t_ms = max(800, min(int(timeout_ms), 8000))
    generation = _DELAY_GENERATION
    try:
        response = await client.get(f"{base}/proxies", headers=headers, timeout=2.0)
        entries = response.json().get("proxies", {}) if response.status_code == 200 else {}
        proxies = {k: v for k, v in entries.items() if isinstance(v, dict)}
    except (httpx.HTTPError, ValueError, AttributeError, TimeoutError):
        proxies = {}
    names = _delay_targets(proxies, group_name, node_names)
    sem = asyncio.Semaphore(32)

    async def probe(name: str) -> int:
        async with sem:
            try:
                response = await client.get(
                    f"{base}/proxies/{quote(name, safe='')}/delay",
                    params={"timeout": str(t_ms), "url": resolved_url},
                    headers=headers, timeout=t_ms / 1000.0 + 0.5,
                )
                if response.status_code == 200:
                    delay = int(response.json().get("delay") or 0)
                    return delay if delay > 0 else -1
            except (httpx.HTTPError, ValueError, TypeError, OverflowError, AttributeError, TimeoutError):
                pass
            return -1

    delays = dict(zip(names, await asyncio.gather(*(probe(name) for name in names))))
    with _PROFILE_LOCK:
        if generation != _DELAY_GENERATION:
            return {}  # A different profile became active while probes were in flight.
        record_delay_cache(delays)
        cached = _cached_delays()
    if group_delays is not None:
        for name, info in proxies.items():
            if info.get("type") in _GROUP_TYPES:
                _, delay = _resolve_leaf(proxies, name, cached, history=False)
                if delay:
                    group_delays[name] = delay
    return delays


class _StickyState:
    """Only a consecutive run against the same profile, group and node counts."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.last_check = float("-inf")
        self.target = None
        self.streak = 0


def sticky_state(store: Any) -> _StickyState:
    state = getattr(store, "_mihomo_sticky_state", None)
    if not isinstance(state, _StickyState):
        state = store._mihomo_sticky_state = _StickyState()
    return state


async def evaluate_sticky_failover(
    client: httpx.AsyncClient,
    store: Any,
    *,
    force_failover: bool = False,
    reason: str = "",
    fail_threshold: int = STICKY_FAIL_STREAK_THRESHOLD,
) -> dict[str, Any]:
    state = sticky_state(store)
    async with state.lock:
        unchanged = {"ok": True, "switched": False}
        if (store.get_setting("mihomo_proxy_enabled", "1") != "1"
                or (not force_failover and store.get_setting("mihomo_auto_failover", "1") != "1")):
            state.streak = 0
            return unchanged

        region_keywords = _region_keywords(store)
        sticky_node = store.get_setting("mihomo_selected_node", "").strip()
        generation = _DELAY_GENERATION
        try:
            response = await client.get(f"{mihomo_controller_url()}/proxies", headers=_mihomo_headers(), timeout=2.5)
            if response.status_code != 200:
                return {"ok": False, "switched": False, "message": f"FlClash HTTP {response.status_code}"}
            proxies = {k: v for k, v in response.json()["proxies"].items() if isinstance(v, dict)}
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return {"ok": False, "switched": False, "message": str(exc)[:120]}

        primary_group = await _live_primary_group(client, proxies)
        group = proxies.get(primary_group, {})
        group_all = [name for name in group.get("all") or [] if isinstance(name, str)]
        group_now = group.get("now") or ""
        # Provider leaves may exist only in 'all'. Nested groups cannot be selected as leaves.
        nodes = [{"name": name, "type": proxies.get(name, {}).get("type")} for name in group_all]
        candidate_nodes = _candidate_names(nodes, region_keywords)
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
            probe = await test_nodes_delay(
                client, node_names=[current_node], test_url=DEFAULT_TEST_URL, timeout_ms=2000,
            )
            if generation != _DELAY_GENERATION:
                return unchanged
            delay_ms = probe.get(current_node, -1)
            if delay_ms > 0:
                state.streak = 0
                if delay_ms <= STICKY_DELAY_MAX_MS:
                    return unchanged
                failover_reason = f"高延迟劣化 ({delay_ms}ms > {STICKY_DELAY_MAX_MS}ms)"
            else:
                state.streak += 1
                if state.streak < fail_threshold:
                    return unchanged
                failover_reason = f"节点连续 {state.streak} 次探测超时"

        delays = await test_nodes_delay(
            client, node_names=candidate_nodes, test_url=DEFAULT_TEST_URL, timeout_ms=2000,
        )
        reachable = [name for name in candidate_nodes if delays.get(name, -1) > 0]
        if not reachable or generation != _DELAY_GENERATION:
            return unchanged
        # An existing /select request or peer update can supersede in-flight probes.
        if (store.get_setting("mihomo_selected_node", "").strip() != sticky_node
                or _region_keywords(store) != region_keywords
                or store.get_setting("mihomo_proxy_enabled", "1") != "1"
                or (not force_failover and store.get_setting("mihomo_auto_failover", "1") != "1")):
            state.streak = 0
            return unchanged
        # A faster healthy node always precedes every node over the threshold.
        best_node = min(reachable, key=delays.__getitem__)
        switched = best_node != current_node or best_node != group_now
        if switched:
            ok, message = await select_mihomo_node(client, best_node, group_name=primary_group)
            if not ok:
                return {"ok": False, "switched": False, "message": message}
            await close_all_connections(client)
        store.set_settings({
            "mihomo_selected_node": best_node,
            "mihomo_last_failover_at": str(int(time.time())),
            "mihomo_last_failover_reason": failover_reason,
        })
        state.streak = 0
        store.peer.schedule_mihomo_action({
            "op": "select", "name": best_node, "group": primary_group, "flush": switched,
        })
        return {"ok": True, "switched": switched, "best_node": best_node, "reason": failover_reason}


async def maybe_run_sticky_failover(client: httpx.AsyncClient, store: Any) -> None:
    state = sticky_state(store)
    now = time.monotonic()
    if state.lock.locked() or now - state.last_check < 30:
        return
    state.last_check = now
    try:
        await evaluate_sticky_failover(client, store)
    except Exception:
        # A controller outage must not interrupt the gateway ticker.
        return


FLCLASH_SERVICE_TARGETS = (
    ("gemini", "Gemini", "https://aistudio.google.com/generate_204", False),
    ("claude", "Claude", "https://claude.ai/cdn-cgi/trace", True),
    ("chatgpt", "ChatGPT", "https://chatgpt.com/cdn-cgi/trace", True),
    ("discord", "Discord", "https://discord.com/api/v10/gateway", False),
    ("google", "Google", "https://www.google.com/generate_204", False),
)
_SERVICE_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
_SERVICE_PROBE_CACHE: dict[str, dict[str, Any]] = {}


def clear_service_probe_cache() -> None:
    _SERVICE_PROBE_CACHE.clear()


def get_flclash_services_status() -> list[dict[str, Any]]:
    return [
        {"id": key, "label": name, "name": name, "status": "pending", "delay_ms": None,
         "ip": "", "region": "", "node": "", "checked_at": 0, **_SERVICE_PROBE_CACHE.get(key, {})}
        for key, name, _, _ in FLCLASH_SERVICE_TARGETS
    ]


async def probe_flclash_services(
    controller_client: httpx.AsyncClient, targets: list[str] | None = None,
    proxy_client: httpx.AsyncClient | None = None, *, measure_warm_rtt: bool = False,
) -> list[dict[str, Any]]:
    known = {entry[0] for entry in FLCLASH_SERVICE_TARGETS}
    if targets is not None and (not isinstance(targets, list)
                                or any(not isinstance(key, str) or key not in known for key in targets)):
        raise ValueError("无效的服务探测目标")
    if proxy_client is None:
        async with httpx.AsyncClient(
            proxy=f"http://127.0.0.1:{mihomo_proxy_port()}", trust_env=False,
            timeout=6.0, follow_redirects=False,
            limits=httpx.Limits(max_keepalive_connections=16, max_connections=16),
        ) as client:
            return await probe_flclash_services(
                controller_client, targets, client, measure_warm_rtt=True
            )

    selected = [entry for entry in FLCLASH_SERVICE_TARGETS if not targets or entry[0] in targets]
    sem = asyncio.Semaphore(8)

    async def check(url: str, trace: bool, timeout: float, *, warm: bool = False) -> dict[str, Any]:
        async with sem:
            start = time.monotonic()
            result: dict[str, Any] = {"ip": "", "region": "", "status": "failed"}
            try:
                response = await asyncio.wait_for(proxy_client.get(url, timeout=timeout, headers=_SERVICE_HEADERS), timeout)
                code = response.status_code
                if 200 <= code < 400 or code in (401, 405):
                    result["status"] = "available"
                elif code in (403, 451):
                    result["status"] = "restricted"
                if trace and code == 200:
                    fields = dict(line.split("=", 1) for line in response.text.splitlines() if "=" in line)
                    result["ip"] = fields.get("ip", "").strip()
                    result["region"] = fields.get("loc", "").strip().upper()
            except (httpx.TimeoutException, asyncio.TimeoutError):
                result["status"] = "timeout"
            except Exception:
                # A failed service or fallback trace must not discard the rest of the batch.
                result["status"] = "failed"
            cold_ms = round((time.monotonic() - start) * 1000)
            delay_ms = cold_ms
            if warm and result["status"] in ("available", "restricted"):
                w_timeout = min(2.5, timeout)
                w_start = time.monotonic()
                try:
                    await asyncio.wait_for(
                        proxy_client.get(url, timeout=w_timeout, headers=_SERVICE_HEADERS),
                        w_timeout,
                    )
                    warm_ms = round((time.monotonic() - w_start) * 1000)
                    delay_ms = min(cold_ms, warm_ms)
                except Exception:
                    pass
            result["delay_ms"] = delay_ms
            result["checked_at"] = time.time()
            return result

    fallback, *results = await asyncio.gather(
        check("https://www.cloudflare.com/cdn-cgi/trace", True, 4.0, warm=False),
        *(check(url, trace, 6.0, warm=measure_warm_rtt) for _, _, url, trace in selected),
    )
    connections = await get_active_connections(controller_client)
    active = connections.get("connections") or connections.get("items") or []
    nodes = {c["host"].lower().rstrip("."): c["landing_node"] for c in active if c.get("landing_node")}
    for (key, _, url, _), result in zip(selected, results):
        if not result["ip"] and result["status"] in ("available", "restricted"):
            result["ip"], result["region"] = fallback["ip"], fallback["region"]
        result["node"] = nodes.get(httpx.URL(url).host, "")
        if result["checked_at"] >= _SERVICE_PROBE_CACHE.get(key, {}).get("checked_at", 0):
            _SERVICE_PROBE_CACHE[key] = result
    return get_flclash_services_status()


async def probe_ai_targets() -> dict[str, Any]:
    """Probe real end-to-end latency & landing exit IP/Region through local FlClash mixed-port (`127.0.0.1:7890`)."""
    proxy_url = f"http://127.0.0.1:{mihomo_proxy_port()}"
    targets = [
        ("aistudio", "Google AI Studio", "https://aistudio.google.com/generate_204"),
        ("anthropic", "Claude / Anthropic", "https://api.anthropic.com"),
        ("discord", "Discord API", "https://discord.com/api/v10/gateway"),
    ]
    results: dict[str, Any] = {}
    exit_info: dict[str, str] = {"ip": "", "loc": "", "colo": "", "warp": ""}

    async with httpx.AsyncClient(
        proxy=proxy_url,
        trust_env=False,
        timeout=6.0,
        follow_redirects=False,
    ) as pclient:

        async def _check_site(key: str, label: str, url: str) -> None:
            t0 = time.monotonic()
            try:
                resp = await pclient.get(url)
                ms = int((time.monotonic() - t0) * 1000)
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

        await asyncio.gather(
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


async def maybe_auto_refresh_due_profiles(client: httpx.AsyncClient) -> int:
    """Check if any URL profiles with `auto_update_minutes > 0` are due for scheduled refresh."""
    store = _load_profiles_store()
    now = time.time()
    refreshed = 0
    for p in list(store.get("profiles") or []):
        if p.get("type") != "url" or not str(p.get("url") or "").strip():
            continue
        iv_min = int(p.get("auto_update_minutes") or 0)
        if iv_min <= 0:
            continue
        last_up = float(p.get("updated_at") or 0.0)
        if (now - last_up) >= (iv_min * 60.0):
            try:
                await refresh_profile(client, str(p["id"]))
                refreshed += 1
            except Exception:
                pass
    return refreshed
