from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response

from .facade import gw

__all__ = (
    '_lottery_background_loop', '_peer_files_changed', '_startup', '_shutdown',
    'logs_api', 'native_admin_page', 'gateway_liveness', 'health',
    '_collect_local_ips', 'gateway_access_info', 'gateway_upstream_status',
    'debug_host', 'zy_admin_ssh_sso',
)


async def _lottery_background_loop() -> None:
    """Background ticker ensuring closed lottery windows, midnight PT waste audits, and FlClash profile auto-updates run on schedule."""
    try:
        from gateway.zy import mihomo_mgr
    except ModuleNotFoundError:
        from zy import mihomo_mgr

    tick_n = 0
    sampled_minute = int(gw().time.time() // 60)
    while True:
        minute = int(gw().time.time() // 60)
        if tick_n == 0 or minute != sampled_minute:
            store = gw().zy_db.get_store()
            if tick_n:
                with gw().contextlib.suppress(Exception):
                    await gw().asyncio.to_thread(gw().vps_monitor.local_telemetry, store, sample=True, force=True)
                    sampled_minute = minute
            if gw()._client is not None:
                with gw().contextlib.suppress(Exception):
                    store.peer.local_services = await gw().vps_monitor.check_services_health(
                        gw()._client, upstream_url=gw().UPSTREAM, mihomo_api_url=mihomo_mgr.mihomo_controller_url())
        try:
            store = gw().zy_db.get_store()
            if tick_n % 6 == 0:
                await store.refresh_upstream_matrix(sync_caps=True)
            await store.peer.tick()
        except Exception:
            pass
        await gw().asyncio.sleep(5.0)
        tick_n += 1
        if tick_n % 6 == 0 and gw()._client is not None:
            try:
                await mihomo_mgr.maybe_run_sticky_failover(gw()._client, gw().zy_db.get_store())
            except Exception:
                pass
        if tick_n % 12 == 0 and gw()._client is not None:
            try:
                await mihomo_mgr.maybe_auto_refresh_due_profiles(gw()._client)
            except Exception:
                pass


async def _peer_files_changed(changed: set[str]) -> None:
    if gw()._client is None:
        return
    if any(name.startswith("aistudio/") for name in changed):
        with gw().contextlib.suppress(gw().httpx.HTTPError, ValueError):
            headers = {"Authorization": f"Bearer {gw()._upstream_admin_token()}"}
            await gw()._client.post(f"{gw().UPSTREAM}/api/accounts/reload", headers=headers, timeout=5)
    if any(name.startswith("mihomo/") for name in changed):
        from gateway.zy import mihomo_mgr
        active = mihomo_mgr.list_profiles().get("active_profile_id")
        if active and (f"mihomo/profiles/{active}.yaml" in changed or "mihomo/profiles/profiles.json" in changed):
            with gw().contextlib.suppress(gw().httpx.HTTPError, ValueError, OSError):
                await mihomo_mgr.activate_profile(gw()._client, active)


async def _startup() -> None:
    store = gw().zy_db.get_store()
    store.peer.start_boot()
    gw()._client = gw().httpx.AsyncClient(
        timeout=gw().httpx.Timeout(connect=15.0, read=None, write=120.0, pool=15.0),
        limits=gw().httpx.Limits(max_connections=300, max_keepalive_connections=80),
        follow_redirects=False,
    )
    loaded = gw().cache_store.load()
    print("[gateway] cache loaded: %d entries" % loaded, flush=True)
    lloaded = gw().log_store.load()
    print("[gateway] logs loaded: %d entries" % lloaded, flush=True)
    qloaded = gw().quota_store.load()
    print("[gateway] quota loaded: %d keys" % qloaded, flush=True)
    tloaded = gw().token_store.load()
    print("[gateway] tokens loaded: %d keys" % tloaded, flush=True)
    gw().app.state.peer = store.peer
    await gw().asyncio.to_thread(gw().vps_monitor.local_telemetry, store, sample=True)
    if store.peer.enabled:
        store.peer.on_files = gw()._peer_files_changed
        store.peer.start()
    gw()._lottery_ticker_task = gw().asyncio.create_task(gw()._lottery_background_loop())
    print("[gateway] zy SQLite store & 4-window lottery ticker initialized", flush=True)
    topped = gw()._ensure_admin_unlimited_quota()
    if topped:
        print("[gateway] admin quota topped up: %d user(s)" % topped, flush=True)
    if not (gw().os.getenv("GATEWAY_ADMIN_PASSWORD") or "").strip():
        gw()._admin_password()
    gw()._admin_portal_token()


async def _shutdown() -> None:
    if gw()._lottery_ticker_task is not None:
        gw()._lottery_ticker_task.cancel()
        if gw()._lottery_ticker_task.get_loop() is gw().asyncio.get_running_loop():
            await gw().asyncio.gather(gw()._lottery_ticker_task, return_exceptions=True)
        gw()._lottery_ticker_task = None
    if getattr(gw().app.state, "peer", None) is not None:
        await gw().app.state.peer.stop()
        gw().app.state.peer.close_boot()
        gw().app.state.peer = None
    # 停机前强制落盘，别把最近 1 秒的日志丢了
    gw().log_store.save(force=True)
    gw()._stop_quick_tunnels()
    if gw()._client is not None:
        await gw()._client.aclose()


async def logs_api(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    kid = (request.query_params.get("key_id") or "").strip() or None
    model = (request.query_params.get("model") or "").strip() or None
    only_err = (request.query_params.get("only_error") or "").strip() in ("1", "true", "yes")
    try:
        limit = int(request.query_params.get("limit") or 300)
    except ValueError:
        limit = 300
    limit = max(1, min(limit, 1000))
    start_ts = gw()._opt_ts(request.query_params.get("start_ts"))
    end_ts = gw()._opt_ts(request.query_params.get("end_ts"))
    rows = gw().log_store.query(kid, model, only_err, limit, start_ts, end_ts)

    # 密钥可能已被删除：用全量 token 表把脱敏名补成真实名字（只影响展示）
    names = gw()._all_token_names()
    logs = []
    for row in rows:
        item = dict(row)
        name = str(item.get("key_name") or "").strip()
        if not name or name.startswith("sk-****"):
            real = names.get(str(item.get("key_id") or ""))
            if real:
                item["key_name"] = real
        logs.append(item)

    key_list = [{"key_id": k, "name": v} for k, v in sorted(names.items(), key=lambda kv: kv[1])]
    return gw().JSONResponse(
        {
            "success": True,
            "stats": gw().log_store.stats(kid, model, only_err, start_ts, end_ts),
            "models": gw().log_store.models_of(kid, start_ts, end_ts),
            "keys": key_list,
            "logs": logs,
        }
    )


async def native_admin_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().admin_auth.session_denied(request, html=True)
    try:
        from gateway.zy.admin_zy_ui import ADMIN_ZY_HTML
        from gateway.zy.csp import csp_html_response
    except ModuleNotFoundError:
        from zy.admin_zy_ui import ADMIN_ZY_HTML
        from zy.csp import csp_html_response

    return csp_html_response(ADMIN_ZY_HTML)


async def gateway_liveness() -> dict[str, bool]:
    """轻量存活探针，不含任何敏感配置或统计。"""
    return {"ok": True}


async def health(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return {
        "ok": True,
        "upstream": gw().UPSTREAM,
        "grace": gw().GRACE,
        "interval": gw().INTERVAL,
        "stats": gw()._stats,
        "cache": gw().cache_store.stats(),
    }


def _collect_local_ips() -> tuple[list[str], list[str]]:
    """Return (tailscale_ips, lan_ips) without blocking network I/O."""
    ts_ips: list[str] = []
    lan_ips: list[str] = []
    seen: set[str] = set()

    def _add(ip_str: str) -> None:
        ip_str = (ip_str or "").strip()
        if not ip_str or ip_str in seen:
            return
        try:
            addr = gw().ipaddress.ip_address(ip_str)
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        seen.add(ip_str)
        if addr in gw().ipaddress.ip_network("100.64.0.0/10"):
            ts_ips.append(ip_str)
        else:
            lan_ips.append(ip_str)

    try:
        with gw().socket.socket(gw().socket.AF_INET, gw().socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
    except Exception:
        pass

    try:
        for info in gw().socket.getaddrinfo(gw().socket.gethostname(), None, gw().socket.AF_INET):
            _add(str(info[4][0]))
    except Exception:
        pass

    return ts_ips, lan_ips


async def gateway_access_info(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    bind_host = gw().os.getenv("GATEWAY_HOST", "127.0.0.1").strip() or "127.0.0.1"
    ts_ips, lan_ips = gw()._collect_local_ips()
    req_host = request.headers.get("host") or f"127.0.0.1:{gw().GATEWAY_PORT}"
    scheme = "https" if gw()._is_https_request(request) else "http"
    current_admin_url = f"{scheme}://{req_host}/admin"

    admin_urls = [current_admin_url]
    local_url = f"http://127.0.0.1:{gw().GATEWAY_PORT}/admin"
    if local_url not in admin_urls:
        admin_urls.append(local_url)
    for ip in ts_ips:
        u = f"http://{ip}:{gw().GATEWAY_PORT}/admin"
        if u not in admin_urls:
            admin_urls.append(u)
    for ip in lan_ips:
        u = f"http://{ip}:{gw().GATEWAY_PORT}/admin"
        if u not in admin_urls:
            admin_urls.append(u)

    quick_url = gw()._read_quick_url()
    portal_path = f"/portal-{gw()._admin_portal_token()}"
    quick_portal_url = f"{quick_url}{portal_path}" if quick_url else ""
    return {
        "success": True,
        "bind_host": bind_host,
        "port": gw().GATEWAY_PORT,
        "current_admin_url": current_admin_url,
        "admin_urls": admin_urls,
        "tailscale_ips": ts_ips,
        "lan_ips": lan_ips,
        "domain_suffix": gw().DOMAIN_SUFFIX,
        "admin_slug": gw().ADMIN_SLUG,
        "quick_url": quick_url,
        "portal_path": portal_path,
        "quick_portal_url": quick_portal_url,
        "quick_allow_admin": gw().QUICK_ALLOW_ADMIN,
        "upstream": gw().UPSTREAM,
    }


async def gateway_upstream_status(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    assert gw()._client is not None

    base_info: dict[str, Any] = {
        "reachable": False,
        "upstream": gw().UPSTREAM,
        "auth_enabled": None,
        "auth_ok": None,
        "accounts_total": 0,
        "accounts_active": 0,
        "accounts_cooling": 0,
        "accounts_expired": 0,
        "total_requests": 0,
        "error": "",
    }
    adm_tok = gw()._upstream_admin_token()
    hdrs: dict[str, str] = {"X-Relay-Source": "sumo-gateway"}
    if adm_tok:
        hdrs["Authorization"] = f"Bearer {adm_tok}"

    try:
        r_health, r_auth, r_rot, r_stats = await gw().asyncio.gather(
            gw()._client.get(f"{gw().UPSTREAM}/health", headers=hdrs, timeout=3.0),
            gw()._client.get(f"{gw().UPSTREAM}/auth/check", headers=hdrs, timeout=3.0),
            gw()._client.get(f"{gw().UPSTREAM}/rotation", headers=hdrs, timeout=3.0),
            gw()._client.get(f"{gw().UPSTREAM}/stats", headers=hdrs, timeout=3.0),
            return_exceptions=True,
        )
        if isinstance(r_health, Exception) or r_health.status_code >= 500:
            err = str(r_health) if isinstance(r_health, Exception) else f"HTTP {r_health.status_code}"
            base_info["error"] = f"无法连接本地反代 ({gw().UPSTREAM}): {err}"
            return base_info

        base_info["reachable"] = r_health.status_code == 200
        if not isinstance(r_auth, Exception) and r_auth.status_code == 200:
            try:
                base_info["auth_enabled"] = bool(r_auth.json().get("auth_enabled"))
            except Exception:
                pass

        if not isinstance(r_rot, Exception):
            if r_rot.status_code == 200:
                base_info["auth_ok"] = True
                try:
                    accs = r_rot.json().get("accounts") or {}
                    if isinstance(accs, dict):
                        base_info["accounts_total"] = len(accs)
                        for st in accs.values():
                            if not isinstance(st, dict):
                                continue
                            if st.get("session_expired"):
                                base_info["accounts_expired"] += 1
                            elif float(st.get("cooldown_remaining") or 0) > 0:
                                base_info["accounts_cooling"] += 1
                            elif st.get("enabled", True):
                                base_info["accounts_active"] += 1
                except Exception:
                    pass
            elif r_rot.status_code == 401:
                base_info["auth_ok"] = False

        if not isinstance(r_stats, Exception) and r_stats.status_code == 200:
            base_info["auth_ok"] = True
            try:
                totals = (r_stats.json() or {}).get("totals") or {}
                base_info["total_requests"] = int(totals.get("requests") or 0)
            except Exception:
                pass
    except Exception as exc:
        base_info["error"] = str(exc)

    return base_info


async def debug_host(request: Request) -> Any:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    host = gw()._host_of(request)
    return {
        "raw_host_header": request.headers.get("host"),
        "parsed_host": host,
        "suffix": gw().DOMAIN_SUFFIX,
        "slug": gw()._slug_of(host),
        "allowed_slug": gw()._allowed_slug(),
        "admin_slug": gw().ADMIN_SLUG,
        "slug_file": str(gw().SLUG_FILE),
        "slug_file_exists": gw().SLUG_FILE.exists(),
        "is_public": gw()._is_public(request),
    }


async def zy_admin_ssh_sso(request: Request, t: str = "") -> Response:
    """Single-use short-lived SSH-minted ticket -> issues gw_admin cookie & redirects to /admin."""
    if gw().edge_check.is_public_host(request):
        return gw().admin_auth.missing()
    direct_admin = gw()._is_admin_entry(request, check_cookie=False)
    if not direct_admin and not gw().GATEWAY_ADMIN_HOST and not gw()._is_portal_login_allowed(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)

    def _fail() -> Response:
        if direct_admin:
            return gw().RedirectResponse(url="/login", status_code=302)
        return gw().JSONResponse({"error": "not found"}, status_code=404)

    ticket = (t or "").strip()
    if len(ticket) < 24:
        return _fail()
    t_path = gw().zy_db.default_db_path().parent / ".ssh_sso_ticket.json"
    try:
        if not t_path.is_file():
            return _fail()
        saved = gw().json.loads(t_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            t_path.unlink(missing_ok=True)
            return _fail()
        if float(saved.get("exp") or 0) < gw().time.time():
            t_path.unlink(missing_ok=True)
            return _fail()
        if not gw().hmac.compare_digest(ticket.encode(), str(saved.get("ticket") or "").encode()):
            return _fail()
        if gw().GATEWAY_ADMIN_HOST and not direct_admin:
            # Redeem only on the dedicated host so no admin cookie lands on the community domain.
            return gw().RedirectResponse(f"https://{gw().GATEWAY_ADMIN_HOST}/__zy/admin/ssh-sso?" + gw().urlencode({"t": ticket}),
                                    302, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        try:
            gw().os.remove(t_path)
        except FileNotFoundError:
            return _fail()
    except Exception:
        with gw().contextlib.suppress(Exception):
            t_path.unlink(missing_ok=True)
        return _fail()
    resp = gw().RedirectResponse(url="/admin", status_code=302)
    await gw()._issue_admin_cookie(resp, request=request, secure=gw()._is_https_request(request),
                                    mfa=True, source="ssh_sso")
    return resp
