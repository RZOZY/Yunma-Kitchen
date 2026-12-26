"""Subscription metadata, remote downloads and the local profile repository."""
from __future__ import annotations

import ipaddress
from typing import Any

import httpx

from .. import mihomo_mgr as _mgr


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
        _mgr._sub_meta_path().write_text(
            _mgr.json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def load_subscription_meta() -> dict[str, Any]:
    p = _mgr._sub_meta_path()
    if not p.is_file():
        return {}
    try:
        data = _mgr.json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_profiles_store(legacy_url_hint: str = "") -> dict[str, Any]:
    """Load `profiles.json`, auto-migrating any legacy single-subscription config if needed."""
    with _mgr._PROFILE_LOCK:
        idx_path = _mgr._profiles_index_path()
        if idx_path.is_file():
            try:
                data = _mgr.json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("profiles"), list):
                    return data
            except Exception:
                pass

        store: dict[str, Any] = {"active_profile_id": "", "profiles": []}
        cfg_path = _mgr.mihomo_config_path()
        legacy_meta = _mgr.load_subscription_meta()
        legacy_url = (legacy_url_hint or str(legacy_meta.get("url") or "")).strip()
        if cfg_path.is_file():
            group_names, proxies_cnt, provs_cnt, rules_cnt = _mgr._config_summary(cfg_path)
            if proxies_cnt or provs_cnt or legacy_url:
                pid = f"prof_{_mgr.secrets.token_hex(4)}"
                raw_text = cfg_path.read_text(encoding="utf-8")
                if raw_text:
                    _mgr._profile_yaml_path(pid).write_text(raw_text, encoding="utf-8")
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
                    "created_at": float(legacy_meta.get("updated_at") or _mgr.time.time()),
                    "updated_at": float(legacy_meta.get("updated_at") or _mgr.time.time()),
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
                _mgr._save_profiles_store(store)
        return store


def _save_profiles_store(store: dict[str, Any]) -> None:
    with _mgr._PROFILE_LOCK:
        idx_path = _mgr._profiles_index_path()
        tmp = idx_path.with_suffix(".json.tmp")
        tmp.write_text(_mgr.json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
        _mgr.os.replace(tmp, idx_path)


def _mask_sub_url(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = _mgr.httpx.URL(url)
        if parsed.host and parsed.scheme in {"http", "https"}:
            return f"{parsed.scheme}://{parsed.netloc.decode('ascii')}/..."
    except (ValueError, _mgr.httpx.InvalidURL):
        pass
    return "***"


def _public_profile(data: dict[str, Any]) -> dict[str, Any]:
    if "url" not in data:
        return data
    return {**data, "url": _mgr._mask_sub_url(str(data.get("url") or ""))}


def list_profiles(legacy_url_hint: str = "") -> dict[str, Any]:
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    active_id = str(store.get("active_profile_id") or "")
    items: list[dict[str, Any]] = []
    for p in store.get("profiles") or []:
        if not isinstance(p, dict):
            continue
        items.append(
            {
                **_mgr._public_profile(p),
                "active": p.get("id") == active_id,
                "url_masked": _mgr._mask_sub_url(str(p.get("url") or "")),
            }
        )
    return {
        "active_profile_id": active_id,
        "count": len(items),
        "override_rules": _mgr.load_override_rules(),
        "profiles": items,
    }


def get_profile_raw_yaml(profile_id: str, legacy_url_hint: str = "") -> dict[str, Any]:
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
    if prof is None:
        raise ValueError(f"未找到配置 {profile_id}")
    ypath = _mgr._profile_yaml_path(profile_id)
    content = ypath.read_text(encoding="utf-8") if ypath.is_file() else ""
    return {"id": profile_id, "name": prof.get("name", ""), "type": prof.get("type", "file"), "yaml": content}


def _extract_profile_title(headers: httpx.Headers) -> str:
    title = (headers.get("profile-title") or "").strip()
    if title.lower().startswith("base64:"):
        b64 = title[7:].strip()
        pad = "=" * ((4 - len(b64) % 4) % 4)
        try:
            return _mgr.base64.b64decode(b64 + pad).decode("utf-8").strip()
        except Exception:
            pass
    if title:
        return title
    cd = headers.get("content-disposition") or ""
    if "filename*=" in cd.lower():
        part = cd.split("filename*=", 1)[1].split(";", 1)[0].strip().strip('"')
        if "''" in part:
            return _mgr.unquote(part.split("''", 1)[1])
    elif "filename=" in cd.lower():
        part = cd.split("filename=", 1)[1].split(";", 1)[0].strip().strip('"')
        if part:
            return _mgr.unquote(part)
    return ""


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
        literal = _mgr.ipaddress.ip_address(host)
    except ValueError:
        return  # DNS names are resolved and pinned by the production fetcher.
    if not _mgr._public_subscription_ip(literal):
        raise ValueError("订阅目标必须为公网地址")


async def _subscription_address(url: httpx.URL) -> str:
    _mgr._validate_subscription_url(url)
    records = await _mgr.asyncio.get_running_loop().getaddrinfo(
        url.raw_host.decode("ascii"), url.port or (443 if url.scheme == "https" else 80),
        type=_mgr.socket.SOCK_STREAM,
    )
    addresses = [_mgr.ipaddress.ip_address(row[4][0]) for row in records]
    if not addresses or not all(map(_mgr._public_subscription_ip, addresses)):
        raise ValueError("订阅目标必须为公网地址")
    return str(next((ip for ip in addresses if ip.version == 4), addresses[0]))


async def _fetch_subscription(raw_url: str) -> httpx.Response:
    # Resolve each hop once. Keep the original Host and TLS identity on the pinned connection.
    try:
        url = _mgr.httpx.URL(raw_url)
        for _ in range(6):
            address = await _mgr._subscription_address(url)
            headers = {
                "Host": url.netloc.decode("ascii"),
                "User-Agent": _mgr.FLCLASH_USER_AGENT,
                "Accept": "application/x-yaml, text/yaml, text/plain, */*",
                "Accept-Encoding": "identity",
            }
            async with _mgr.httpx.AsyncClient(trust_env=False, timeout=25.0) as fetcher:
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
                        if len(content) + len(chunk) > _mgr._SUBSCRIPTION_LIMIT:
                            raise ValueError("订阅文件超过 8 MiB")
                        content.extend(chunk)
                    return _mgr.httpx.Response(
                        200, content=bytes(content),
                        headers={k: v for k, v in response.headers.items() if k != "content-encoding"},
                    )
    except (_mgr.httpx.HTTPError, _mgr.httpx.InvalidURL, OSError, UnicodeError):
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
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)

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
        _mgr._validate_subscription_url(_mgr.httpx.URL(url))
        if isinstance(client, _mgr.httpx.AsyncClient):
            resp = await _mgr.asyncio.wait_for(_mgr._fetch_subscription(url), timeout=30.0)
        else:
            # Injected offline controllers supply a complete response without DNS.
            resp = await client.get(
                url,
                headers={"User-Agent": _mgr.FLCLASH_USER_AGENT,
                         "Accept": "application/x-yaml, text/yaml, text/plain, */*"},
                follow_redirects=False,
                timeout=25.0,
            )
            if resp.status_code != 200:
                raise ValueError(f"拉取订阅失败（HTTP {resp.status_code}）")
            content = getattr(resp, "content", None)
            if not isinstance(content, (bytes, bytearray)):
                content = resp.text.encode("utf-8")
            if len(content) > _mgr._SUBSCRIPTION_LIMIT:
                raise ValueError("订阅文件超过 8 MiB")
    except _mgr.httpx.InvalidURL:
        raise ValueError("无效订阅地址") from None
    except _mgr.asyncio.TimeoutError:
        raise ValueError("拉取订阅超时") from None

    decoded_yaml = _mgr._maybe_decode_base64_yaml(resp.text)
    safe_cfg, names = _mgr.build_safe_mihomo_config(decoded_yaml)
    userinfo = _mgr.parse_subscription_userinfo(
        resp.headers.get("subscription-userinfo") or resp.headers.get("Subscription-Userinfo")
    )
    header_title = _mgr._extract_profile_title(resp.headers)
    now = _mgr.time.time()

    pid = str(existing["id"]) if existing else f"prof_{_mgr.secrets.token_hex(4)}"
    final_name = (
        name.strip()
        or (str(existing.get("name") or "").strip() if existing else "")
        or header_title
        or f"订阅配置 #{len(store['profiles']) + 1}"
    )
    _mgr._profile_yaml_path(pid).write_text(decoded_yaml, encoding="utf-8")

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

    with _mgr._PROFILE_LOCK:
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
        _mgr._save_profiles_store(store)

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
        reload_res = await _mgr._write_and_reload_config(
            client, safe_cfg, names, meta=meta, selected_map=selected_map
        )

    return {
        "ok": True,
        "profile": {**_mgr._public_profile(entry), "active": is_active, "url_masked": _mgr._mask_sub_url(url)},
        "profiles": _mgr.list_profiles(),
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
    decoded_yaml = _mgr._maybe_decode_base64_yaml(text)
    safe_cfg, names = _mgr.build_safe_mihomo_config(decoded_yaml)
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    existing = (
        next((p for p in store["profiles"] if p.get("id") == profile_id), None)
        if profile_id
        else None
    )
    now = _mgr.time.time()
    pid = str(existing["id"]) if existing else f"prof_{_mgr.secrets.token_hex(4)}"
    final_name = (
        name.strip()
        or (str(existing.get("name") or "").strip() if existing else "")
        or f"本地 YAML #{len(store['profiles']) + 1}"
    )
    _mgr._profile_yaml_path(pid).write_text(decoded_yaml, encoding="utf-8")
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
    with _mgr._PROFILE_LOCK:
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
        _mgr._save_profiles_store(store)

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
        reload_res = await _mgr._write_and_reload_config(
            client, safe_cfg, names, meta=meta, selected_map=selected_map
        )
    return {
        "ok": True,
        "profile": {**_mgr._public_profile(entry), "active": is_active, "url_masked": _mgr._mask_sub_url(entry["url"])},
        "profiles": _mgr.list_profiles(),
        **reload_res,
    }


async def activate_profile(
    client: httpx.AsyncClient,
    profile_id: str,
    *,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    """Switch active FlClash profile, hot-reload core, and replay its saved per-group selections."""
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
    if prof is None:
        raise ValueError(f"未找到配置 {profile_id}")
    ypath = _mgr._profile_yaml_path(profile_id)
    if not ypath.is_file():
        if prof.get("type") == "url" and prof.get("url"):
            return await _mgr.save_url_profile(
                client,
                str(prof["url"]),
                name=str(prof.get("name") or ""),
                profile_id=profile_id,
                auto_update_minutes=int(prof.get("auto_update_minutes") or 720),
                activate=True,
            )
        raise ValueError("该配置的本地 YAML 文件缺失，请重新更新或导入")

    raw_yaml = ypath.read_text(encoding="utf-8")
    safe_cfg, names = _mgr.build_safe_mihomo_config(raw_yaml)
    with _mgr._PROFILE_LOCK:
        store["active_profile_id"] = profile_id
        prof["node_count"] = len(names)
        prof["group_count"] = len(safe_cfg.get("proxy-groups") or [])
        prof["rule_count"] = len(safe_cfg.get("rules") or [])
        _mgr._save_profiles_store(store)

    meta = {
        "profile_id": profile_id,
        "source": prof.get("type", "file"),
        "url": prof.get("url", ""),
        "profile_title": prof.get("name", ""),
        "updated_at": prof.get("updated_at", _mgr.time.time()),
        **(prof.get("userinfo") or {}),
    }
    reload_res = await _mgr._write_and_reload_config(
        client,
        safe_cfg,
        names,
        meta=meta,
        selected_map=dict(prof.get("selected_map") or {}),
    )
    return {"ok": True, "active_profile_id": profile_id, "profiles": _mgr.list_profiles(), **reload_res}


async def refresh_profile(
    client: httpx.AsyncClient,
    profile_id: str,
    *,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    prof = next((p for p in store["profiles"] if p.get("id") == profile_id), None)
    if prof is None:
        raise ValueError(f"未找到配置 {profile_id}")
    if prof.get("type") != "url" or not str(prof.get("url") or "").strip():
        raise ValueError("本地 YAML 配置没有远程订阅 URL，请直接编辑 YAML")
    is_active = store.get("active_profile_id") == profile_id
    return await _mgr.save_url_profile(
        client,
        str(prof["url"]),
        name=str(prof.get("name") or ""),
        profile_id=profile_id,
        auto_update_minutes=int(prof.get("auto_update_minutes") or 720),
        activate=is_active,
    )


async def refresh_all_profiles(client: httpx.AsyncClient, *, legacy_url_hint: str = "") -> dict[str, Any]:
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    url_profs = [p for p in store["profiles"] if p.get("type") == "url" and str(p.get("url") or "").strip()]
    updated = 0
    errors: list[str] = []
    for p in url_profs:
        try:
            await _mgr.refresh_profile(client, str(p["id"]))
            updated += 1
        except Exception as exc:
            errors.append(f"{p.get('name')}: {exc}")
    return {
        "ok": len(errors) == 0,
        "updated_count": updated,
        "errors": errors,
        "profiles": _mgr.list_profiles(),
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
            await _mgr.asyncio.wait_for(_mgr._subscription_address(_mgr.httpx.URL(url.strip())), timeout=10)
        except (_mgr.httpx.InvalidURL, OSError):
            raise ValueError("无效订阅地址") from None
    with _mgr._PROFILE_LOCK:
        store = _mgr._load_profiles_store()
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
        _mgr._save_profiles_store(store)
    return {"ok": True, "profiles": _mgr.list_profiles()}


async def delete_profile(client: httpx.AsyncClient, profile_id: str) -> dict[str, Any]:
    store = _mgr._load_profiles_store()
    with _mgr._PROFILE_LOCK:
        before = len(store["profiles"])
        store["profiles"] = [p for p in store["profiles"] if p.get("id") != profile_id]
        if len(store["profiles"]) == before:
            raise ValueError(f"未找到配置 {profile_id}")
        ypath = _mgr._profile_yaml_path(profile_id)
        if ypath.is_file():
            try:
                ypath.unlink()
            except OSError:
                pass
        was_active = store.get("active_profile_id") == profile_id
        next_active = str(store["profiles"][0]["id"]) if (was_active and store["profiles"]) else ""
        if was_active:
            store["active_profile_id"] = next_active
        _mgr._save_profiles_store(store)

    if was_active:
        if next_active:
            await _mgr.activate_profile(client, next_active)
        else:
            _mgr.clear_delay_cache()
            # Reset to clean direct config
            cfg_path = _mgr.mihomo_config_path()
            if cfg_path.is_file():
                try:
                    cfg_path.unlink()
                except OSError:
                    pass
            _mgr.write_default_direct_config_if_missing()
            _mgr._save_subscription_meta({})
            try:
                await client.put(
                    f"{_mgr.mihomo_controller_url()}/configs?force=true",
                    headers=_mgr._mihomo_headers(),
                    json={"path": str(cfg_path.resolve())},
                    timeout=5.0,
                )
            except Exception:
                pass
    return {"ok": True, "profiles": _mgr.list_profiles()}


async def update_override_rules_and_reload(
    client: httpx.AsyncClient,
    rules: list[str],
    *,
    legacy_url_hint: str = "",
) -> dict[str, Any]:
    saved = _mgr.save_override_rules(rules)
    store = _mgr._load_profiles_store(legacy_url_hint=legacy_url_hint)
    active_id = str(store.get("active_profile_id") or "")
    reload_res: dict[str, Any] = {}
    if active_id:
        reload_res = await _mgr.activate_profile(client, active_id)
    return {"ok": True, "override_rules": saved, **reload_res}


# Backward-compatible wrappers for single-URL / YAML callers
async def import_subscription(
    client: httpx.AsyncClient,
    subscription_url: str,
    *,
    name: str = "",
    profile_id: str | None = None,
) -> dict[str, Any]:
    return await _mgr.save_url_profile(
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
    return await _mgr.save_yaml_profile(
        client,
        raw_yaml_text,
        name=profile_title,
        profile_id=profile_id,
        activate=True,
    )


async def maybe_auto_refresh_due_profiles(client: httpx.AsyncClient) -> int:
    """Check if any URL profiles with `auto_update_minutes > 0` are due for scheduled refresh."""
    store = _mgr._load_profiles_store()
    now = _mgr.time.time()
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
                await _mgr.refresh_profile(client, str(p["id"]))
                refreshed += 1
            except Exception:
                pass
    return refreshed
