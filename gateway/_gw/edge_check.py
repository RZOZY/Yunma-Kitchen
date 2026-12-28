"""Enforce the public/admin boundary before routing, including auth endpoints."""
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
    # Reading the singleton must not initialize a store on a scanner request.
    store = gw().zy_db._GLOBAL_STORE
    return getattr(store, "public_base_url", gw().os.getenv("PUBLIC_BASE_URL", "")).strip().rstrip("/").lower()


def is_public_host(request):
    host = gw()._host_of(request).rstrip(".")
    if host in PUBLIC_HOSTS:
        return True
    admin = gw().GATEWAY_ADMIN_HOST.rstrip(".")
    if not admin or admin in gw().admin_auth.LOOPBACK:
        return False
    try:
        parent = (gw().urlsplit(public_base_url()).hostname or "").rstrip(".")
    except ValueError:
        return False
    return bool(parent and parent not in gw().admin_auth.LOOPBACK and parent != admin
                and host in (parent, "www." + parent))


def admin_callback(request):
    return (request.scope["path"].rstrip("/") == "/auth/discord/callback"
            and request.query_params.get("state", "").startswith("admin."))


class PublicDomainGuard:
    def __init__(self, app, *, verify=None):
        self.app = app
        self.verify = verify

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)
        path = scope["path"].rstrip("/")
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
            await gw().admin_auth.missing()(scope, receive, send)


async def run_edge_check():
    """Probe the actual ASGI boundary with isolated identities and no live credentials or writes."""
    checks = []

    async def endpoint(scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
        else:
            await Response(status_code=200)(scope, receive, send)

    async def verify(request):
        identity = request.scope["state"]
        return bool(identity.get("admin") and identity.get("unlocked"))

    guard = PublicDomainGuard(endpoint, verify=verify)
    hosts = PUBLIC_HOSTS | {"admin.yunmaomao.org", "127.0.0.1"}
    for host in sorted(hosts):
        for state in range(1, 5):
            for path in (*PERMANENT, *sorted(RETIRED), *GATED, "/admin/zy", "/__zy/admin/overview",
                         "/__gateway/health", "/api/token/", "/api/portal/gate"):
                protected = path.rstrip("/") != "/api/portal/gate"
                allowed = (host not in PUBLIC_HOSTS or not protected or (
                    host == "yunmaomao.org" and state == 4 and gw().GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN
                    and not path.startswith(PERMANENT) and path not in RETIRED))
                for kind in ("http", "websocket"):
                    events = []

                    async def capture(message):
                        events.append(message)

                    scope = dict(type=kind, path=path, method="GET", headers=[(b"host", host.encode())],
                                 query_string=b"", state=dict(member=state > 1, admin=state >= 3, unlocked=state == 4))
                    await guard(scope, None, capture)
                    first = events[0]
                    if kind == "websocket":
                        expected = 101 if allowed else 1008
                        status = 101 if first["type"] == "websocket.accept" else first.get("code")
                        ok = status == expected
                    else:
                        expected = 200 if allowed else 404
                        status = first["status"]
                        ok = status == expected and (allowed or (
                            events[1]["body"] == gw().admin_auth.missing().body
                            and first["headers"] == gw().admin_auth.missing().raw_headers))
                    checks.append(dict(host=host, path=path, state=state, protocol=kind,
                                       expected=expected, status=status, ok=ok))
    return {"ok": all(item["ok"] for item in checks), "checks": checks}


async def admin_edge_check(request: Request):
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return await gw().run_edge_check()
