"""Host classification and fail-closed checks before routing or lease I/O."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from fastapi import Request
from starlette.requests import HTTPConnection
from starlette.responses import RedirectResponse, Response

from .facade import gw

PUBLIC_HOSTS = {"yunmaomao.org", "www.yunmaomao.org"}
PERMANENT = (
    "/login", "/portal-", "/upstream", "/__gateway/login", "/__gateway/my-quota",
    "/__zy/admin/ssh-sso", "/__zy/admin/auth/public-options", "/__zy/admin/auth/2fa/totp",
    "/__zy/admin/auth/passkey/login", "/__zy/admin/auth/bridge-redeem",
    "/auth/discord/admin-login", "/auth/discord/admin-callback",
)
RETIRED = {"/quota", "/logs", "/slug", "/admin-legacy", "/my"}
GATED = ("/admin", "/__zy/admin", "/__gateway", "/api/token", "/auth/discord/admin-bind")


def public_base_url():
    store = gw().zy_db._GLOBAL_STORE
    return getattr(store, "public_base_url", gw().os.getenv("PUBLIC_BASE_URL", "")).strip().rstrip("/").lower()


def _parent_host() -> str:
    try:
        parent = (urlsplit(public_base_url()).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""
    return "" if parent in gw().admin_auth.LOOPBACK else parent


def _public_hosts() -> set[str]:
    result = {h.rstrip(".").lower() for h in PUBLIC_HOSTS if h}
    parent = _parent_host()
    if parent:
        result.update((parent, "www." + parent))
    return result


def is_public_host(request):
    host = gw()._host_of(request).rstrip(".").lower()
    if host in PUBLIC_HOSTS:
        return True
    admin = (gw().GATEWAY_ADMIN_HOST or "").strip().rstrip(".").lower()
    parent = _parent_host()
    return bool(parent and host != admin and host in (parent, "www." + parent))


def _cf_spoofed(request) -> bool:
    return any(key.lower().startswith("cf-") for key in request.headers)


def _peer_hosts() -> set[str]:
    hosts = {item.strip().rstrip(".").lower() for item in gw().os.getenv("GATEWAY_PEER_HOSTS", "").split(",") if item.strip()}
    peer_url = gw().os.getenv("GATEWAY_PEER_URL", "").strip()
    if peer_url:
        try:
            parsed = urlsplit(peer_url)
            if parsed.hostname:
                hosts.add(parsed.hostname.rstrip(".").lower())
        except ValueError:
            pass
    return hosts


def _is_peer_host(host: str) -> bool:
    if host in _peer_hosts():
        return True
    parent = _parent_host() or "yunmaomao.org"
    return bool(re.fullmatch(r"peer-[a-z0-9-]+\.(?:yunmaomao\.org|" + re.escape(parent) + r")", host))


def _active_slug_host(host: str) -> bool:
    suffix = (gw().DOMAIN_SUFFIX or "").lower()
    if not suffix or suffix == ".example.com" or not host.endswith(suffix):
        return False
    label = host[:-len(suffix)].rstrip(".")
    active = str(gw()._allowed_slug() or "").strip().lower()
    configured = str(gw().ADMIN_SLUG or "").strip().lower()
    return bool(label and label in {active, configured})


def _allow_unlisted() -> bool:
    return gw().os.getenv("GATEWAY_ALLOW_UNLISTED_HOSTS", "0").strip() == "1"


def _classify(request):
    host = gw()._host_of(request).rstrip(".").lower()
    if not host:
        return "unknown"
    loopback = host in gw().admin_auth.LOOPBACK
    if (loopback or host == "testserver" or gw()._is_literal_ip(host)) and _cf_spoofed(request):
        return "unknown"
    quick = host.endswith(".trycloudflare.com")
    if quick and host != gw()._quick_host().rstrip(".").lower():
        return "unknown"
    if host in PUBLIC_HOSTS:
        return "public"
    if _is_peer_host(host):
        return "peer"
    if loopback or (host == "testserver" and getattr(request.client, "host", "") == "testclient"):
        return "loopback"
    if (is_public_host(request) or quick or host == gw().GATEWAY_ADMIN_HOST.rstrip(".").lower()
            or _active_slug_host(host) or _allow_unlisted()):
        return "public"
    return "unknown"


def admin_callback(request):
    return (request.scope["path"].rstrip("/") == "/auth/discord/callback"
            and request.query_params.get("state", "").startswith("admin."))


async def _missing(scope, receive, send):
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
    else:
        await gw().admin_auth.missing()(scope, receive, send)


def _portal_admin_ok(request) -> bool:
    if request.scope["type"] == "websocket" or gw()._host_of(request).startswith("www."):
        return False
    identity = gw().admin_auth.portal_identity(request)
    if not identity:
        return False
    try:
        store = gw().zy_db.get_store()
        admin_id = str(store.get_setting("admin_discord_id", "") or "").strip()
        user = store.get_discord_user(identity["did"])
        return bool(admin_id and identity["did"] == admin_id and user
                    and not user.get("is_banned") and int(user.get("session_ver", 0)) == int(identity["sv"]))
    except Exception:
        return False


def _sync_token(request):
    token = (request.headers.get("X-Zy-Sync-Token") or "").strip()
    if not token:
        return None
    try:
        from gateway.zy.local_login_script import consume_sync_token
    except ModuleNotFoundError:
        from zy.local_login_script import consume_sync_token
    try:
        return consume_sync_token(token, burn=False)
    except Exception:
        return None


class PublicDomainGuard:
    def __init__(self, app, *, verify=None):
        self.app = app
        self.verify = verify

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)
        host_class = _classify(request)
        state = scope.setdefault("state", {})
        state["host_class"] = host_class
        path = scope["path"].rstrip("/") or "/"
        method = scope.get("method", "")

        if host_class == "unknown":
            return await _missing(scope, receive, send)
        if path == "/auth/discord/logout" and method != "POST":
            return await _missing(scope, receive, send)
        if host_class == "peer":
            if scope["type"] != "http" or method not in ("GET", "POST") or not path.startswith("/__zy/peer/"):
                return await _missing(scope, receive, send)
            return await self.app(scope, receive, send)
        if path in ("/api/portal/account-sync", "/__zy/admin/accounts/sync-by-token"):
            if scope["type"] != "http" or method != "POST":
                return await _missing(scope, receive, send)
            if host_class != "loopback" and path != "/api/portal/account-sync":
                return await _missing(scope, receive, send)
            if "x-zy-sync-token" in request.headers:
                tok_info = _sync_token(request)
                if not isinstance(tok_info, dict) or not tok_info:
                    return await _missing(scope, receive, send)
                state["verified_sync_token"] = tok_info
            elif host_class != "loopback":
                return await _missing(scope, receive, send)
        if host_class == "loopback":
            return await self.app(scope, receive, send)

        if path.startswith("/__zy/peer"):
            return await _missing(scope, receive, send)
        if path == "/api/portal/admin" or path.startswith("/api/portal/admin/"):
            if not _portal_admin_ok(request):
                return await _missing(scope, receive, send)

        callback = admin_callback(request)
        permanent = path.startswith(PERMANENT) or path in RETIRED
        if not (permanent or path.startswith(GATED) or callback) or not is_public_host(request):
            return await self.app(scope, receive, send)

        enabled = (gw().GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN and not permanent
                   and not gw()._host_of(request).startswith("www."))
        if enabled and callback:
            ticket = gw().admin_auth.read_token(gw()._admin_secret(),
                request.query_params["state"].removeprefix("admin."), "discord")
            enabled = ticket.get("mode") == "admin_bind"
        if enabled and await (self.verify or gw()._admin_auth.verify_public_state4)(request):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        elif callback and enabled:
            await RedirectResponse("/portal", 302, headers=gw().admin_auth.NO_STORE)(scope, receive, send)
        else:
            await _missing(scope, receive, send)


async def run_edge_check():
    checks = []

    async def endpoint(scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
        else:
            await Response(status_code=200)(scope, receive, send)

    async def verify(request):
        state = request.scope.get("state", {})
        return bool(state.get("admin") and state.get("unlocked"))

    guard = PublicDomainGuard(endpoint, verify=verify)
    parent = _parent_host() or "yunmaomao.org"
    hosts = sorted(_public_hosts() | {"peer-check." + parent, "127.0.0.1", "unknown.invalid"})
    for host in hosts:
        for state_no in range(1, 5):
            for path in ("/", "/admin/zy", "/__zy/peer/ping", "/api/portal/account-sync"):
                for kind in ("http", "websocket"):
                    events = []

                    async def capture(message):
                        events.append(message)

                    scope = dict(type=kind, path=path, method="GET", headers=[(b"host", host.encode())],
                                 query_string=b"", state={"admin": state_no >= 3, "unlocked": state_no == 4},
                                 client=("127.0.0.1", 51001))
                    await guard(scope, None, capture)
                    status = (events[0].get("status") if events and kind == "http"
                              else (101 if events and events[0]["type"] == "websocket.accept" else 1008))
                    klass = _classify(HTTPConnection(scope))
                    allowed = klass == "loopback" and path != "/api/portal/account-sync"
                    if klass == "peer":
                        allowed = kind == "http" and path.startswith("/__zy/peer/")
                    elif klass == "public":
                        allowed = not path.startswith("/__zy/peer")
                        if path == "/api/portal/account-sync":
                            allowed = False
                        if path.startswith(("/admin", "/__zy/admin", "/__gateway", "/api/token")):
                            allowed = (state_no == 4 and gw().GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN
                                       and not host.startswith("www."))
                    elif klass == "unknown":
                        allowed = False
                    expected = 200 if allowed and kind == "http" else (101 if allowed else (404 if kind == "http" else 1008))
                    checks.append(dict(host=host, path=path, state=state_no, protocol=kind,
                                       expected=expected, status=status, ok=status == expected))
    return {"ok": all(item["ok"] for item in checks), "checks": checks}


async def admin_edge_check(request: Request):
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return await gw().run_edge_check()
