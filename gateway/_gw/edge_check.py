"""Enforce the public/admin boundary before routing, including auth endpoints."""
import httpx
from fastapi import Request
from starlette.requests import HTTPConnection

from .facade import gw

PUBLIC_HOSTS = {"yunmaomao.org", "www.yunmaomao.org"}


class PublicDomainGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope["path"] + "/"
            if (path.startswith(("/__zy/admin/", "/admin/", "/upstream/"))
                    and gw()._host_of(HTTPConnection(scope)).rstrip(".") in PUBLIC_HOSTS):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await gw().admin_auth.missing()(scope, receive, send)
                return
        await self.app(scope, receive, send)


async def run_edge_check():
    checks = []
    overview = "/__zy/admin/overview"
    matrix = [(host, path, 404) for host in sorted(PUBLIC_HOSTS)
              for path in (overview, "/__zy/admin/ssh-sso", "/__zy/admin/auth/status",
                           "/admin/", "/upstream/")]
    matrix.extend([("admin.yunmaomao.org", overview, 401),
                   ("127.0.0.1", overview, 401),
                   ("yunmaomao.org", "/api/portal/gate", 200)])
    transport = httpx.ASGITransport(app=gw().app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport) as client:
        for host, path, expected in matrix:
            response = await client.get(f"https://{host}{path}")
            checks.append(dict(host=host, path=path, expected=expected,
                               status=response.status_code, ok=response.status_code == expected))
    return {"ok": all(item["ok"] for item in checks), "checks": checks}


async def admin_edge_check(request: Request):
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    return await gw().run_edge_check()
