"""Multiple independent OpenAI-compatible upstreams with per-upstream concurrency limits."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
import threading
import time
import uuid
import weakref
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from anyio import CancelScope
from contextlib import AsyncExitStack
from fastapi.responses import JSONResponse, Response, StreamingResponse

from aistudio_api.config import resolve_data_dir
from aistudio_api.infrastructure.utils.common import atomic_write_json
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("moon_upstream")

DEFAULT_BASE_URL = ""
DEFAULT_API_KEY = ""
DEFAULT_PREFIX = "up-"
DEFAULT_MODELS: tuple[str, ...] = ()
_MODEL_CACHE_TTL = 300.0
_cfg_lock = threading.Lock()
_upstreams_cache: list[dict[str, Any]] | None = None
_model_cache: dict[str, tuple[float, list[str]]] = {}
_stats_map: dict[str, dict[str, Any]] = {}

_semaphores: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]
] = weakref.WeakKeyDictionary()
_pacing_locks: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, asyncio.Lock]
] = weakref.WeakKeyDictionary()
_last_dispatch_ts: dict[str, float] = {}

VALID_ACCESS_SCOPES = ("public", "whitelist", "admin_only")
VALID_OUTBOUND_MODES = ("direct", "flclash", "custom_proxy")


def _storage_path() -> Path:
    return resolve_data_dir() / "independent_upstreams.json"


_RESERVED_UPSTREAM_HOSTS = {
    "localhost",
    "metadata",
    "metadata.google.internal",
    "instance-data",
    "instance-data.ec2.internal",
}
_RESERVED_UPSTREAM_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
)


def _is_blocked_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    return bool(
        not ip.is_global
        or getattr(ip, "is_site_local", False)
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


_INTERNAL_SERVICE_PORTS = {3001, 7890, 8080, 9090}


def _allow_private_upstream_opt_in() -> bool:
    return os.getenv("AISTUDIO_UPSTREAM_ALLOW_PRIVATE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _is_metadata_or_unroutable_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    return bool(
        ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or str(ip).startswith("169.254.")
    )


def _validate_upstream_url(base_url: str) -> str:
    """Only HTTP(S) API origins are allowed. Local proxies have a separate policy."""
    raw = str(base_url or "").strip()
    if not raw:
        raise ValueError("Base URL 不能为空")
    if "\\" in raw or any(c.isspace() or ord(c) < 32 for c in raw):
        raise ValueError("Base URL 格式无效")
    parsed = urlsplit(raw)
    if parsed.query or parsed.fragment or "%" in parsed.netloc:
        raise ValueError("Base URL 不能包含查询参数、片段或编码主机名")
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"不支持的 Base URL 协议: {parsed.scheme or '(空)'}（仅允许 http/https）"
        )
    if not parsed.hostname:
        raise ValueError("Base URL 缺少有效主机名")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Base URL 禁止携带用户名或密码")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Base URL 端口无效") from exc

    normalized = raw.rstrip("/")
    if port == 0:
        raise ValueError("Base URL 端口无效")
    eff_port = port or (443 if scheme == "https" else 80)
    allow_private = _allow_private_upstream_opt_in()

    host = parsed.hostname.strip().rstrip(".").lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].lower()
    if not host:
        raise ValueError("Base URL 缺少有效主机名")
    if host in {"metadata", "metadata.google.internal", "instance-data", "instance-data.ec2.internal"}:
        raise ValueError(f"禁止访问云元数据保留域名: {host}")
    if not allow_private and (
        host in _RESERVED_UPSTREAM_HOSTS or host.endswith(_RESERVED_UPSTREAM_SUFFIXES)
    ):
        raise ValueError(f"禁止访问本机/内网/元数据保留域名: {host}")
    if allow_private and eff_port in _INTERNAL_SERVICE_PORTS and (
        host in _RESERVED_UPSTREAM_HOSTS or host in {"127.0.0.1", "::1"}
    ):
        raise ValueError(f"禁止指向网关/内核自身服务端口: {eff_port}")
    # RFC 2606 保留 TLD：.invalid 公网永不解析，等价于 DNS gaierror 分支，
    # 避免部分环境把 NXDOMAIN 劫持成保留/伪造 IP 而破坏离线单测兼容性。
    if host == "invalid" or host.endswith(".invalid"):
        return normalized

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _is_metadata_or_unroutable_ip(literal_ip):
            raise ValueError(f"禁止访问链路本地或元数据保留 IP: {host}")
        if allow_private:
            if literal_ip.is_loopback and eff_port in _INTERNAL_SERVICE_PORTS:
                raise ValueError(f"禁止指向网关/内核自身服务端口: {eff_port}")
            return normalized
        if _is_blocked_ip(literal_ip):
            raise ValueError(f"禁止访问内网或保留 IP 地址: {host}")
        return normalized

    try:
        infos = socket.getaddrinfo(
            host,
            eff_port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror:
        raise ValueError("无法解析上游域名") from None
    if not infos:
        raise ValueError("无法解析上游域名")

    for info in infos:
        sockaddr = info[4] if len(info) > 4 else None
        addr = str(sockaddr[0]) if isinstance(sockaddr, tuple) and sockaddr else ""
        if not addr:
            raise ValueError("无效上游地址")
        try:
            resolved_ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            raise ValueError("无效上游地址") from None
        if _is_metadata_or_unroutable_ip(resolved_ip):
            raise ValueError(
                f"上游域名解析到元数据或保留地址: {host} -> {resolved_ip}"
            )
        if not allow_private and _is_blocked_ip(resolved_ip):
            raise ValueError(
                f"上游域名解析到内网或保留 IP 地址: {host} -> {resolved_ip}"
            )
    return normalized


def _legacy_moon_path() -> Path:
    return resolve_data_dir() / "moon_upstream.json"


def _default_moon_entry() -> dict[str, Any]:
    enabled_raw = os.getenv("AISTUDIO_MOON_ENABLED", "1").strip().lower()
    try:
        conc = max(1, int(os.getenv("AISTUDIO_MOON_MAX_CONCURRENCY", "1")))
    except ValueError:
        conc = 1
    return {
        "id": "moon",
        "name": "moon",
        "enabled": enabled_raw not in {"0", "false", "no", "off"},
        "base_url": os.getenv("AISTUDIO_MOON_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/"),
        "api_key": os.getenv("AISTUDIO_MOON_API_KEY", DEFAULT_API_KEY).strip(),
        "prefix": os.getenv("AISTUDIO_MOON_PREFIX", DEFAULT_PREFIX),
        "max_concurrency": conc,
    }


def _parse_whitelist_ids(raw: Any) -> list[str]:
    if isinstance(raw, list):
        tokens = [str(x).strip() for x in raw]
    elif isinstance(raw, str):
        tokens = [x.strip() for x in raw.replace("，", ",").replace("\n", ",").split(",")]
    else:
        tokens = []
    out: list[str] = []
    for tok in tokens:
        if tok and tok not in out:
            out.append(tok)
    return out


def _normalize_entry(raw: dict[str, Any], fallback_id: str | None = None) -> dict[str, Any]:
    uid = str(raw.get("id") or fallback_id or uuid.uuid4().hex[:8]).strip()
    prefix = str(raw.get("prefix") if raw.get("prefix") is not None else "").strip()
    name = str(raw.get("name") or prefix.rstrip("-") or uid).strip()
    try:
        conc = max(1, int(raw.get("max_concurrency") or 1))
    except (TypeError, ValueError):
        conc = 1
    try:
        min_iv = max(0.0, min(300.0, float(raw.get("min_interval_sec") or 0.0)))
    except (TypeError, ValueError):
        min_iv = 0.0
    scope = str(raw.get("access_scope") or "public").strip().lower()
    if scope not in VALID_ACCESS_SCOPES:
        scope = "public"
    outbound_mode = str(raw.get("outbound_mode") or "direct").strip().lower()
    if outbound_mode not in VALID_OUTBOUND_MODES:
        outbound_mode = "direct"
    return {
        "id": uid,
        "name": name,
        "enabled": bool(raw.get("enabled", True)),
        "base_url": str(raw.get("base_url") or "").strip().rstrip("/"),
        "api_key": str(raw.get("api_key") or "").strip(),
        "prefix": prefix,
        "max_concurrency": conc,
        "min_interval_sec": round(min_iv, 2),
        "access_scope": scope,
        "whitelist_discord_ids": _parse_whitelist_ids(raw.get("whitelist_discord_ids")),
        "outbound_mode": outbound_mode,
        "flclash_group": str(raw.get("flclash_group") or "").strip(),
        "custom_proxy_url": str(raw.get("custom_proxy_url") or "").strip(),
        "protection_note": str(raw.get("protection_note") or "").strip()[:240],
    }


def load_upstreams() -> list[dict[str, Any]]:
    global _upstreams_cache
    with _cfg_lock:
        if _upstreams_cache is not None:
            return [dict(x) for x in _upstreams_cache]

    path = _storage_path()
    items: list[dict[str, Any]] | None = None
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw_list = data.get("upstreams") if isinstance(data, dict) else data
            if isinstance(raw_list, list):
                items = [_normalize_entry(x) for x in raw_list if isinstance(x, dict)]
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取 independent_upstreams.json 失败: %s", exc)

    if items is None:
        items = []

    with _cfg_lock:
        _upstreams_cache = [dict(x) for x in items]
    return [dict(x) for x in items]


def _save_upstreams(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    global _upstreams_cache
    normalized = [_normalize_entry(x) for x in items]
    atomic_write_json(_storage_path(), {"upstreams": normalized}, mode=0o600)
    with _cfg_lock:
        _upstreams_cache = [dict(x) for x in normalized]
    _semaphores.clear()
    return [dict(x) for x in normalized]


def _get_stats(uid: str) -> dict[str, Any]:
    s = _stats_map.get(uid)
    if s is None:
        s = {
            "in_flight": 0,
            "total_requests": 0,
            "success_count": 0,
            "error_count": 0,
            "last_latency_ms": None,
            "last_error": "",
        }
        _stats_map[uid] = s
    return s


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:6]}...{key[-4:]}"


def _get_semaphore(upstream: dict[str, Any]) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    per_loop = _semaphores.get(loop)
    if per_loop is None:
        per_loop = {}
        _semaphores[loop] = per_loop
    uid = upstream["id"]
    sem = per_loop.get(uid)
    if sem is None:
        sem = asyncio.Semaphore(max(1, int(upstream.get("max_concurrency") or 1)))
        per_loop[uid] = sem
    return sem


def _get_pacing_lock(uid: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _pacing_locks.get(loop)
    if per_loop is None:
        per_loop = {}
        _pacing_locks[loop] = per_loop
    lk = per_loop.get(uid)
    if lk is None:
        lk = asyncio.Lock()
        per_loop[uid] = lk
    return lk


def is_caller_allowed(
    upstream: dict[str, Any],
    *,
    caller_discord_id: str = "",
    caller_is_admin: bool = False,
) -> bool:
    """Enforce access_scope isolation (public / whitelist / admin_only) for sensitive OAuth upstreams."""
    scope = str(upstream.get("access_scope") or "public").strip().lower()
    if scope == "public" or caller_is_admin:
        return True
    if scope == "admin_only":
        return False
    if scope == "whitelist":
        did = (caller_discord_id or "").strip()
        allowed = upstream.get("whitelist_discord_ids") or []
        return bool(did and did in allowed)
    return True


def resolve_effective_proxy_url(upstream: dict[str, Any], explicit_proxy: str | None = None) -> str | None:
    mode = str(upstream.get("outbound_mode") or "direct").strip().lower()
    if mode == "flclash":
        port = int(os.getenv("MIHOMO_MIXED_PORT", "7890").strip() or "7890")
        if not 1 <= port <= 65535:
            raise ValueError("无效本地代理端口")
        return f"http://127.0.0.1:{port}"
    if mode != "custom_proxy":
        return None
    custom = str(explicit_proxy or upstream.get("custom_proxy_url") or "").strip()
    try:
        parsed = urlsplit(custom)
        if (parsed.scheme not in {"http", "https", "socks5", "socks5h"}
                or not parsed.hostname or parsed.port == 0 or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment or "\\" in custom
                or any(c.isspace() or ord(c) < 32 for c in custom)):
            raise ValueError
        host = parsed.hostname.rstrip(".").lower()
        if host != "localhost":
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                if (not host or "%" in host or host in _RESERVED_UPSTREAM_HOSTS
                        or host.endswith(_RESERVED_UPSTREAM_SUFFIXES)):
                    raise ValueError
            else:
                if not ip.is_loopback and _is_blocked_ip(ip):
                    raise ValueError
    except ValueError:
        raise ValueError("自定义代理地址无效") from None
    return custom


async def _enforce_min_interval(upstream: dict[str, Any], *, max_wait_sec: float = 20.0) -> float:
    """Serialize & pace requests when min_interval_sec > 0 (e.g. Claude Code OAuth anti-ban pacing).

    Returns 0.0 when cleared to proceed, or >0 retry_after seconds if cooldown wait exceeds max_wait_sec.
    """
    min_iv = float(upstream.get("min_interval_sec") or 0.0)
    if min_iv <= 0.0:
        return 0.0
    uid = str(upstream["id"])
    lk = _get_pacing_lock(uid)
    async with lk:
        now = time.monotonic()
        last = _last_dispatch_ts.get(uid, 0.0)
        if last > 0.0:
            wait = (last + min_iv) - now
            if wait > max_wait_sec:
                return round(wait, 1)
            if wait > 0:
                await asyncio.sleep(wait)
        _last_dispatch_ts[uid] = time.monotonic()
    return 0.0


def match_upstream(model: str) -> dict[str, Any] | None:
    """Match an enabled independent upstream by longest prefix."""
    text = model or ""
    candidates = [
        u for u in load_upstreams()
        if u.get("enabled") and u.get("prefix") and text.startswith(u["prefix"])
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda u: len(u["prefix"]), reverse=True)
    return candidates[0]


def _default_models_for(upstream: dict[str, Any]) -> list[str]:
    prefix = upstream.get("prefix") or ""
    if upstream.get("id") == "moon" or prefix == "moon-":
        raw = os.getenv("AISTUDIO_MOON_MODELS", "").strip()
        bases = [m.strip() for m in raw.split(",") if m.strip()] if raw else list(DEFAULT_MODELS)
        return [m if m.startswith(prefix) else f"{prefix}{m}" for m in bases]
    return []


async def fetch_upstream_models(
    upstream: dict[str, Any], *, force: bool = False
) -> list[str]:
    if not upstream.get("enabled"):
        return []
    uid = upstream["id"]
    prefix = upstream.get("prefix") or ""
    if uid == "moon" and os.getenv("AISTUDIO_MOON_MODELS", "").strip():
        return _default_models_for(upstream)

    now = time.monotonic()
    cached = _model_cache.get(uid)
    if not force and cached and (now - cached[0]) < _MODEL_CACHE_TTL:
        return list(cached[1])

    base_url = str(upstream.get("base_url") or "").rstrip("/")
    api_key = str(upstream.get("api_key") or "")
    if not base_url:
        return _default_models_for(upstream)

    base_url = await asyncio.to_thread(_validate_upstream_url, base_url)
    url = f"{base_url}/v1/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    eff_proxy = resolve_effective_proxy_url(upstream)
    try:
        async with httpx.AsyncClient(
            proxy=eff_proxy,
            trust_env=False,
            timeout=10.0,
            follow_redirects=False,
        ) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json().get("data") or []
        bases: list[str] = []
        for item in data:
            mid = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
            if not mid or mid.startswith(("流式扛截断-", "抗截断-", "续写-")):
                continue
            prefixed = mid if (not prefix or mid.startswith(prefix)) else f"{prefix}{mid}"
            if prefixed not in bases:
                bases.append(prefixed)
        if bases:
            _model_cache[uid] = (now, bases)
            return list(bases)
    except Exception as exc:  # noqa: BLE001
        logger.warning("拉取独立上游 [%s] 模型失败: %s", upstream.get("name"), type(exc).__name__)
        if force:
            raise

    if cached:
        return list(cached[1])
    return _default_models_for(upstream)


async def fetch_all_prefixed_models(*, force: bool = False) -> list[tuple[dict[str, Any], str]]:
    enabled = [u for u in load_upstreams() if u.get("enabled")]
    if not enabled:
        return []
    lists = await asyncio.gather(
        *(fetch_upstream_models(u, force=force) for u in enabled),
        return_exceptions=True,
    )
    out: list[tuple[dict[str, Any], str]] = []
    for u, res in zip(enabled, lists):
        if isinstance(res, list):
            for mid in res:
                out.append((u, mid))
    return out


def _proxy_for_display(value: str) -> str:
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.query or parsed.fragment:
            return "***"
    except ValueError:
        return "***"
    return value


def _to_ui_item(u: dict[str, Any]) -> dict[str, Any]:
    uid = u["id"]
    cached = _model_cache.get(uid)
    models = list(cached[1]) if cached else _default_models_for(u)
    return {
        "id": uid,
        "name": u["name"],
        "enabled": u["enabled"],
        "base_url": u["base_url"],
        "api_key_masked": _mask_key(u["api_key"]),
        "has_api_key": bool(u["api_key"]),
        "prefix": u["prefix"],
        "max_concurrency": u["max_concurrency"],
        "min_interval_sec": u.get("min_interval_sec", 0.0),
        "access_scope": u.get("access_scope", "public"),
        "whitelist_discord_ids": list(u.get("whitelist_discord_ids") or []),
        "outbound_mode": u.get("outbound_mode", "direct"),
        "flclash_group": u.get("flclash_group", ""),
        "custom_proxy_url": _proxy_for_display(u.get("custom_proxy_url", "")),
        "protection_note": u.get("protection_note", ""),
        "models": models,
        "stats": dict(_get_stats(uid)),
    }


def list_ui_upstreams() -> list[dict[str, Any]]:
    return [_to_ui_item(u) for u in load_upstreams()]


def create_upstream(data: dict[str, Any]) -> dict[str, Any]:
    items = load_upstreams()
    prefix = str(data.get("prefix") or "").strip()
    if not prefix:
        raise ValueError("模型前缀不能为空（例如 foo-）")
    if any(u.get("prefix") == prefix for u in items):
        raise ValueError(f"模型前缀 {prefix} 已存在")
    base_url = str(data.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("Base URL 不能为空")
    base_url = _validate_upstream_url(base_url)
    uid = uuid.uuid4().hex[:8]
    entry = _normalize_entry({**data, "id": uid, "base_url": base_url}, fallback_id=uid)
    resolve_effective_proxy_url(entry)
    items.append(entry)
    _save_upstreams(items)
    return _to_ui_item(entry)


def update_upstream(uid: str, patch: dict[str, Any]) -> dict[str, Any]:
    items = load_upstreams()
    idx = next((i for i, u in enumerate(items) if u["id"] == uid), None)
    if idx is None:
        raise KeyError(f"未找到上游 {uid}")
    cur = dict(items[idx])
    if "name" in patch and patch["name"] is not None:
        cur["name"] = str(patch["name"]).strip() or cur["name"]
    if "enabled" in patch and patch["enabled"] is not None:
        cur["enabled"] = bool(patch["enabled"])
    if "base_url" in patch and patch["base_url"] is not None:
        new_base_url = _validate_upstream_url(str(patch["base_url"]).strip().rstrip("/"))
        old_base_url = str(cur.get("base_url") or "")
        old_parts = urlsplit(old_base_url)
        new_parts = urlsplit(new_base_url)
        origin_changed = (
            old_parts.scheme.lower(),
            old_parts.netloc.lower(),
        ) != (
            new_parts.scheme.lower(),
            new_parts.netloc.lower(),
        )
        if origin_changed:
            existing_key = str(cur.get("api_key") or "").strip()
            raw_patch_key = patch.get("api_key") if "api_key" in patch else None
            patch_key = str(raw_patch_key).strip() if raw_patch_key is not None else ""
            has_new_key = bool(patch_key) and "*" not in patch_key
            if existing_key and not has_new_key:
                raise ValueError(
                    "修改上游地址时必须重新提供 API Key，不可沿用旧密钥"
                )
        cur["base_url"] = new_base_url
    if "api_key" in patch and patch["api_key"] is not None:
        k = str(patch["api_key"]).strip()
        if k and "*" not in k:
            cur["api_key"] = k
    if "prefix" in patch and patch["prefix"] is not None:
        new_prefix = str(patch["prefix"]).strip()
        if not new_prefix:
            raise ValueError("模型前缀不能为空")
        if any(u["id"] != uid and u.get("prefix") == new_prefix for u in items):
            raise ValueError(f"模型前缀 {new_prefix} 已被其他上游占用")
        cur["prefix"] = new_prefix
    if "max_concurrency" in patch and patch["max_concurrency"] is not None:
        cur["max_concurrency"] = max(1, int(patch["max_concurrency"]))
    for extra_key in (
        "min_interval_sec",
        "access_scope",
        "whitelist_discord_ids",
        "outbound_mode",
        "flclash_group",
        "custom_proxy_url",
        "protection_note",
    ):
        if extra_key in patch and patch[extra_key] is not None:
            if extra_key == "custom_proxy_url" and patch[extra_key] == "***":
                continue
            cur[extra_key] = patch[extra_key]
    items[idx] = _normalize_entry(cur, fallback_id=uid)
    resolve_effective_proxy_url(items[idx])
    _model_cache.pop(uid, None)
    _save_upstreams(items)
    return _to_ui_item(items[idx])


def delete_upstream(uid: str) -> None:
    items = load_upstreams()
    new_items = [u for u in items if u["id"] != uid]
    if len(new_items) == len(items):
        raise KeyError(f"未找到上游 {uid}")
    _model_cache.pop(uid, None)
    _stats_map.pop(uid, None)
    _save_upstreams(new_items)


async def refresh_upstream(uid: str) -> dict[str, Any]:
    items = load_upstreams()
    u = next((x for x in items if x["id"] == uid), None)
    if u is None:
        raise KeyError(f"未找到上游 {uid}")
    t0 = time.monotonic()
    models = await fetch_upstream_models(u, force=True)
    return {
        "ok": True,
        "count": len(models),
        "models": models,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "upstream": _to_ui_item(u),
    }


# ------------------------------------------------------------------ 兼容旧单上游调用


def is_moon_model(model: str) -> bool:
    return match_upstream(model) is not None


def strip_prefix(model: str, upstream: dict[str, Any] | None = None) -> str:
    u = upstream or match_upstream(model)
    prefix = (u.get("prefix") if u else DEFAULT_PREFIX) or ""
    if prefix and model.startswith(prefix):
        return model[len(prefix):]
    return model


def list_prefixed_models() -> list[str]:
    out: list[str] = []
    for u in load_upstreams():
        if u.get("enabled"):
            out.extend(_default_models_for(u))
    return out


async def fetch_prefixed_models(*, force: bool = False) -> list[str]:
    return [mid for _, mid in await fetch_all_prefixed_models(force=force)]


def get_ui_state() -> dict[str, Any]:
    items = list_ui_upstreams()
    if items:
        return items[0]
    return _to_ui_item(_default_moon_entry())


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    items = load_upstreams()
    uid = items[0]["id"] if items else "moon"
    return update_upstream(uid, patch)


async def forward_openai_chat(
    body: dict[str, Any],
    real_model: str,
    *,
    upstream: dict[str, Any] | None = None,
    proxy_url: str | None = None,
    upstream_prefix: str = "",
    caller_discord_id: str = "",
    caller_is_admin: bool = False,
) -> Response:
    """Forward OpenAI chat/completions to the matched independent upstream under concurrency & cooldown locks."""
    u = upstream or match_upstream(real_model)
    if u is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": f"未找到模型 {real_model} 对应的独立上游", "type": "invalid_request_error", "code": 404}},
        )

    if not is_caller_allowed(u, caller_discord_id=caller_discord_id, caller_is_admin=caller_is_admin):
        scope = str(u.get("access_scope") or "admin_only")
        msg = (
            f"独立上游 [{u['name']}] 处于防封保护隔离模式（{scope}），当前账号无权调用。"
        )
        return JSONResponse(
            status_code=403,
            content={"error": {"message": msg, "type": "permission_error", "code": 403}},
        )

    uid = u["id"]
    stats = _get_stats(uid)
    upstream_model = f"{upstream_prefix}{strip_prefix(real_model, u)}"
    payload = dict(body)
    payload["model"] = upstream_model
    stream = bool(payload.get("stream"))
    if stream:
        so = payload.get("stream_options")
        so_dict = dict(so) if isinstance(so, dict) else {}
        so_dict.setdefault("include_usage", True)
        payload["stream_options"] = so_dict

    try:
        proxy_url = resolve_effective_proxy_url(u, proxy_url)
        base_url = await asyncio.to_thread(_validate_upstream_url, str(u.get("base_url") or "").rstrip("/"))
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": f"独立上游地址不安全或无效: {exc}",
                    "type": "invalid_request_error",
                    "code": 400,
                }
            },
        )
    url = f"{base_url}/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {u['api_key']}",
        "Content-Type": "application/json",
    }
    timeout = httpx.Timeout(300.0, connect=20.0)
    sem = _get_semaphore(u)

    if not stream:
        async with sem:
            retry_wait = await _enforce_min_interval(u)
            if retry_wait > 0:
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(int(retry_wait) + 1)},
                    content={
                        "error": {
                            "message": f"独立上游 [{u['name']}] 防封冷却保护中，请 {retry_wait:.0f} 秒后再试",
                            "type": "rate_limit_error",
                            "code": 429,
                        }
                    },
                )
            stats["in_flight"] += 1
            stats["total_requests"] += 1
            t0 = time.monotonic()
            try:
                async with httpx.AsyncClient(
                    proxy=proxy_url,
                    trust_env=False,
                    timeout=timeout,
                    follow_redirects=False,
                ) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                stats["last_latency_ms"] = int((time.monotonic() - t0) * 1000)
                if resp.status_code < 400:
                    stats["success_count"] += 1
                    stats["last_error"] = ""
                else:
                    stats["error_count"] += 1
                    stats["last_error"] = f"HTTP {resp.status_code}"
                return Response(
                    content=resp.content,
                    status_code=resp.status_code,
                    media_type=resp.headers.get("content-type", "application/json"),
                )
            except Exception as exc:  # noqa: BLE001
                stats["error_count"] += 1
                stats["last_error"] = type(exc).__name__
                logger.warning("独立上游 [%s] 非流式失败 (%s): %s", u["name"], upstream_model, type(exc).__name__)
                return JSONResponse(
                    status_code=502,
                    content={
                        "error": {
                            "message": f"独立上游 [{u['name']}] 连接失败",
                            "type": "upstream_error",
                            "code": 502,
                        }
                    },
                )
            finally:
                stats["in_flight"] = max(0, stats["in_flight"] - 1)

    resources = AsyncExitStack()
    handed_off = False
    pending_first: asyncio.Task[bytes] | None = None

    def _finish_request():
        stats["in_flight"] = max(0, stats["in_flight"] - 1)

    async def _stop_first(task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _cleanup():
        with CancelScope(shield=True):
            await resources.aclose()

    class _MoonStream(StreamingResponse):
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:
                await _cleanup()

    await sem.acquire()
    resources.callback(sem.release)
    try:
        retry_wait = await _enforce_min_interval(u)
        if retry_wait > 0:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(int(retry_wait) + 1)},
                content={
                    "error": {
                        "message": f"独立上游 [{u['name']}] 防封冷却保护中，请 {retry_wait:.0f} 秒后再试",
                        "type": "rate_limit_error",
                        "code": 429,
                    }
                },
            )
        stats["in_flight"] += 1
        resources.callback(_finish_request)
        stats["total_requests"] += 1
        t0 = time.monotonic()
        try:
            client = httpx.AsyncClient(
                proxy=proxy_url,
                trust_env=False,
                timeout=timeout,
                follow_redirects=False,
            )
            resources.push_async_callback(client.aclose)
            req = client.build_request("POST", url, headers=headers, json=payload)
            resp = await client.send(req, stream=True)
            resources.push_async_callback(resp.aclose)
        except Exception as exc:  # noqa: BLE001
            stats["error_count"] += 1
            stats["last_error"] = type(exc).__name__
            logger.warning("独立上游 [%s] 流式建连失败 (%s): %s", u["name"], upstream_model, type(exc).__name__)
            return JSONResponse(
                status_code=502,
                content={
                    "error": {
                        "message": f"独立上游 [{u['name']}] 连接失败",
                        "type": "upstream_error",
                        "code": 502,
                    }
                },
            )

        if resp.status_code >= 400:
            err_bytes = await resp.aread()
            stats["error_count"] += 1
            stats["last_error"] = f"HTTP {resp.status_code}"
            return Response(
                content=err_bytes,
                status_code=resp.status_code,
                media_type=resp.headers.get("content-type", "application/json"),
            )

        raw_iter = resp.aiter_raw().__aiter__()
        preflight_raw = (os.getenv("AISTUDIO_STREAM_PREFLIGHT_SEC") or "").strip()
        try:
            preflight_sec = max(0.0, float(preflight_raw)) if preflight_raw else 8.0
        except ValueError:
            preflight_sec = 8.0

        first_chunk: bytes | None = None
        if preflight_sec > 0:
            pending_first = asyncio.create_task(raw_iter.__anext__())
            resources.push_async_callback(_stop_first, pending_first)
            done, _ = await asyncio.wait({pending_first}, timeout=preflight_sec)
            if pending_first in done:
                try:
                    candidate = pending_first.result()
                    pending_first = None
                except StopAsyncIteration:
                    stats["error_count"] += 1
                    stats["last_error"] = "HTTP 502: empty stream"
                    return JSONResponse(
                        status_code=502,
                        content={"error": {"message": "上游返回了空回复", "type": "empty_response", "code": 502}},
                    )
                except Exception as exc:  # noqa: BLE001
                    stats["error_count"] += 1
                    stats["last_error"] = type(exc).__name__
                    return JSONResponse(
                        status_code=502,
                        content={"error": {"message": "上游流式读取异常", "type": "upstream_error", "code": 502}},
                    )

                from aistudio_api.application import request_log

                cand_text = candidate.decode("utf-8", errors="replace") if isinstance(candidate, (bytes, bytearray)) else str(candidate)
                err_short, err_blob = request_log.extract_error_info(cand_text)
                if err_short:
                    aligned = request_log.extract_error_status(err_blob or cand_text) or 502
                    stats["error_count"] += 1
                    stats["last_error"] = f"HTTP {aligned}: {err_short[:150]}"
                    return JSONResponse(
                        status_code=aligned,
                        content={"error": {"message": err_short, "type": "upstream_error", "code": aligned}},
                    )
                first_chunk = candidate

        async def _stream_body():
            try:
                if first_chunk is not None:
                    yield first_chunk
                elif pending_first is not None:
                    try:
                        yield await pending_first
                    except StopAsyncIteration:
                        return
                async for chunk in raw_iter:
                    yield chunk
                stats["success_count"] += 1
                stats["last_error"] = ""
                stats["last_latency_ms"] = int((time.monotonic() - t0) * 1000)
            finally:
                await _cleanup()

        response = _MoonStream(
            _stream_body(),
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "text/event-stream"),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        handed_off = True
        return response
    finally:
        if not handed_off:
            await _cleanup()
