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

# Implementations resolve these dependencies through this module at call time.
import asyncio
import base64 as base64
import ipaddress as ipaddress
import json as json
import math
import os
import re
import secrets
import socket as socket
import threading
import time
from collections import deque
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import quote as quote, unquote as unquote

import httpx as httpx
import yaml

from .db import get_data_dir

_READER_STARTED_AT = time.time()
_GATE_MAX_AGE = 120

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

_CONFIG_CACHE_KEY: tuple[Path, int, int] | None = None
_CONFIG_SUMMARY: tuple[tuple[str, ...], int, int, int] = ((), 0, 0, 0)

_SUBSCRIPTION_LIMIT = 8 * 1024**2

_GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay"}
_BUILTIN_NON_LEAF = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL"}
_INFO_NODE = re.compile(
    r"剩余流量|剩餘流量|流量剩余|到期|套餐|官网|官網|重置|过期|過期|expire|expiry|traffic|reset|quota",
    re.IGNORECASE,
)

_DELAY_CACHE: dict[str, tuple[float, int]] = {}
_DELAY_GENERATION = 0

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


def egress_gate_snapshot(store, *, primary_group="", locked_groups=(), top_google_rule_ok=False):
    """Read the published decision without initializing sticky state or renewing its lease."""
    root = getattr(getattr(store, "peer", None), "root", None)
    if not isinstance(root, (str, os.PathLike)):
        root = get_data_dir()
    try:
        state = json.loads((Path(root) / "mihomo" / "egress_gate.json").read_bytes())
    except (OSError, ValueError, RecursionError):
        state = None
    if not isinstance(state, dict):
        state = {}
    blocked = state.get("blocked") is not False
    config_blocked = bool(state.get("config_blocked"))
    updated = state.get("updated_at")
    try:
        verified_at = float(updated) if type(updated) in (float, int) else 0.0
    except OverflowError:
        verified_at = 0.0
    if not math.isfinite(verified_at):
        verified_at = 0.0
    age = time.time() - verified_at
    effective_ok = (not blocked and not config_blocked and verified_at > 0
                    and verified_at >= _READER_STARTED_AT and 0 <= age <= _GATE_MAX_AGE)
    reason = state.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "" if effective_ok else "台湾出口验证状态不可用或已过期"
    return {
        "blocked": blocked, "effective_ok": effective_ok, "reason": reason, "verified_at": verified_at,
        "primary_group": primary_group, "locked_groups": list(locked_groups),
        "top_google_rule_ok": top_google_rule_ok,
    }


def _write_gate(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{secrets.token_hex(8)}.tmp")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class _StickyState:
    """Serialize route changes and keep profile failures latched across selector repairs."""

    def __init__(self, *, root: Path, enabled: bool) -> None:
        self.lock = asyncio.Lock()
        self.last_check = float("-inf")
        self.target = None
        self.streak = 0
        self.enabled = enabled
        self.route_block_reason = "等待验证台湾出口锁定" if enabled else ""
        self.config_block_reason = ""
        self._gate = root / "mihomo" / "egress_gate.json"
        # Compose mounts only data/aistudio into the API container.
        self._api_gate = root / "aistudio" / "mihomo" / "egress_gate.json"
        try:
            previous = json.loads(self._gate.read_bytes())
        except FileNotFoundError:
            previous = {}
        except (OSError, ValueError, RecursionError):
            previous = None
        if not isinstance(previous, dict) or previous.get("config_blocked"):
            self.config_block_reason = "需重新加载配置并验证台湾出口"
        self.publish_gate()

    @property
    def egress_block_reason(self) -> str:
        return self.config_block_reason or self.route_block_reason

    @property
    def egress_blocked(self) -> bool:
        return bool(self.egress_block_reason)

    def set_egress_block(self, reason: str) -> None:
        self.route_block_reason = reason
        self.publish_gate()

    def set_config_block(self, reason: str) -> None:
        self.config_block_reason = reason
        self.publish_gate()

    def publish_gate(self) -> None:
        payload = json.dumps({
            "blocked": self.egress_blocked,
            "config_blocked": bool(self.config_block_reason),
            "reason": self.egress_block_reason,
            "updated_at": time.time(),
        }, ensure_ascii=False).encode("utf-8")
        try:
            _write_gate(self._gate, payload)
            _write_gate(self._api_gate, payload)
        except OSError:
            # Never leave a previous allow decision in place on a failed publish.
            self.route_block_reason = "无法发布台湾出口验证状态"
            for path in (self._gate, self._api_gate):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise


def sticky_enabled(store: Any) -> bool:
    return store.get_setting("mihomo_proxy_enabled", "1") == "1"


def sticky_state(store: Any) -> _StickyState:
    state = getattr(store, "_mihomo_sticky_state", None)
    if not isinstance(state, _StickyState):
        state = store._mihomo_sticky_state = _StickyState(root=store.peer.root, enabled=sticky_enabled(store))
    elif not state.enabled and sticky_enabled(store):
        state.enabled = True
        state.last_check = float("-inf")
        state.set_egress_block("等待验证台湾出口锁定")
    return state


def clear_service_probe_cache() -> None:
    _SERVICE_PROBE_CACHE.clear()


def get_flclash_services_status() -> list[dict[str, Any]]:
    return [
        {"id": key, "label": name, "name": name, "status": "pending", "delay_ms": None,
         "ip": "", "region": "", "node": "", "checked_at": 0, **_SERVICE_PROBE_CACHE.get(key, {})}
        for key, name, _, _ in FLCLASH_SERVICE_TARGETS
    ]


# Initialize shared state and function defaults before importing implementations.
# They look up collaborators on this module at call time so replacements stay visible.
from ._mihomo.config_builder import (  # noqa: E402, F401
    _apply_selected_map,
    _maybe_decode_base64_yaml,
    _sanitize_rel_filename,
    _write_and_reload_config,
    build_safe_mihomo_config,
    load_override_rules,
    save_override_rules,
    write_default_direct_config_if_missing,
)
from ._mihomo.profiles import (  # noqa: E402, F401
    _extract_profile_title,
    _fetch_subscription,
    _load_profiles_store,
    _mask_sub_url,
    _public_profile,
    _public_subscription_ip,
    _save_profiles_store,
    _save_subscription_meta,
    _subscription_address,
    _validate_subscription_url,
    activate_profile,
    delete_profile,
    get_profile_raw_yaml,
    import_subscription,
    import_yaml_text,
    list_profiles,
    load_subscription_meta,
    maybe_auto_refresh_due_profiles,
    parse_subscription_userinfo,
    refresh_all_profiles,
    refresh_profile,
    save_url_profile,
    save_yaml_profile,
    update_override_rules_and_reload,
    update_profile_metadata,
)
from ._mihomo.runtime import (  # noqa: E402, F401
    _live_primary_group,
    _ordered_group_names,
    _primary_group_name,
    _read_mihomo_status,
    _resolve_leaf,
    clear_mihomo_logs,
    close_all_connections,
    close_single_connection,
    get_active_connections,
    get_mihomo_logs,
    get_mihomo_status,
    probe_ai_targets,
    probe_flclash_services,
    select_locked,
    select_mihomo_node,
    set_outbound_mode,
)
from ._mihomo.failover import (  # noqa: E402, F401
    _candidate_names,
    _delay_targets,
    _region_keywords,
    build_sticky_policy_snapshot,
    evaluate_sticky_failover,
    match_region_keywords,
    maybe_run_sticky_failover,
    test_nodes_delay,
)
