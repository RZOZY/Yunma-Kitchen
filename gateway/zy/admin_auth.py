"""Administrator authentication routes, authoritative state and session leases."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from urllib.parse import quote, urlencode, urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.middleware import Middleware
from starlette.requests import HTTPConnection

from . import db, discord_auth, token_crypto
from ._auth.crypto_webauthn import (
    ADMIN_STEPUP_SECONDS, HARDWARE, NO_STORE, PORTAL_LEASE, USER_ID, _DEFAULT_PORTAL_SECRET,
    _bch, _cbor, _ceremony, _ecc, _gf_mul, _portal_file_secret, _public_key,
    assertion, b64, clear_admin_cookies, cookie, failure, hash_password, issue_stepup,
    locked, methods, missing, options, portal_identity, portal_secret, qr_svg, read_token,
    registration, session_denied, sign, stepup_until, success, token_hash, totp_code,
    totp_setup, transport_hints, unavailable, unb64, verify_password, verify_totp,
)
from ._db.admin_settings import (
    ADMIN_SESSION_LEASE_SECONDS, ADMIN_TRUSTED_LEASE_SECONDS, Last2FAProtected,
    device_id, lease_seconds, mask_client_ip, summarize_user_agent,
)
from .discord_auth import get_discord_api_base, get_discord_authorize_url, is_oauth_prefetch
from .identity import identity
from .request_origin import same_origin_write

TOTP_AAD = "admin_totp_v1"
PREFIX = "/__zy/admin/auth"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
BRIDGE_HEADERS = {**NO_STORE, "Referrer-Policy": "no-referrer"}


class AuthDenied(Exception):
    def __init__(self, response):
        self.response = response


async def auth_error(request, exc):
    if exc.response.status_code == 503 and getattr(request.state, "public_state4_ok", False):
        return missing()
    return exc.response


def lease_fields(data):
    return dict(lease_id=data["lease_id"], admin_ver=data.get("admin_ver", data.get("ver")),
                write_epoch=data["write_epoch"])


def _last_2fa_protected():
    return JSONResponse({"success": False, "code": Last2FAProtected.code, "message": Last2FAProtected.message},
                        status_code=409, headers=NO_STORE)


async def rpc(store, op, **payload):
    try:
        result = await store.peer.admin_auth_rpc(op, payload)
    except (OSError, RuntimeError, httpx.HTTPError):
        raise AuthDenied(unavailable()) from None
    if not isinstance(result, dict):
        raise AuthDenied(unavailable())
    if result.get("ok") is True:
        return result
    code = result.get("code")
    if code == Last2FAProtected.code:
        raise AuthDenied(_last_2fa_protected())
    if code == "admin_locked" and op in ("admin_change", "revoke_devices"):
        raise AuthDenied(locked())
    if code == "admin_locked" and op in ("verify_lease", "touch_lease", "verify_portal_admin", "create_portal_lease"):
        return None
    if code == "admin_auth_rejected" and op in ("admin_change", "consume_nonce", "create_lease", "redeem_ssh_sso"):
        raise ValueError("operation rejected")
    raise AuthDenied(unavailable())


async def auth_state(store, request=None, *, read_only=False):
    if request is not None and getattr(request.state, "public_state4_ok", False):
        return request.state.admin_state
    if store.peer.is_auth_primary():
        return store.admin_state()
    return (await rpc(store, "get_state", read_only=read_only))["state"]


async def change(store, ver, updates=None, *, request=None, refresh_request=None, **fields):
    request = request or refresh_request
    if request is not None:
        fields["usable_rp_ids"] = request.app.state.admin_auth.usable_rp_ids(request)
        if getattr(request.state, "public_state4_ok", False):
            if refresh_request is not None:
                fields["portal_refresh"] = request.state.portal_refresh
        elif getattr(request.state, "admin_lease", None):
            fields["caller"] = dict(lease_fields(request.state.admin_lease),
                                    browser_bind_hash=request.state.browser_bind_hash)
            fields["standalone_refresh"] = refresh_request is not None
        elif refresh_request is not None:
            raise AuthDenied(locked())
    result = await rpc(store, "admin_change", ver=ver, updates=updates or {}, **fields)
    if refresh_request is not None:
        refresh_request.state.refreshed_lease = result["lease"]
    if store.peer.enabled and store.peer.is_auth_primary():
        await store.peer.sync_admin(notify=True)
    return result["ver"]


def device_info(request):
    app = request.scope.get("app")
    aa = getattr(getattr(app, "state", None), "admin_auth", None)
    raw_ip = aa.gw._client_ip(request) if aa is not None else (request.client.host if request.client else "")
    return dict(device_label=summarize_user_agent(request.headers.get("user-agent", "")),
                ip_masked=mask_client_ip(raw_ip))


async def create_lease(request, ver, source, **fields):
    try:
        result = await rpc(db.get_store(), "create_lease", admin_ver=ver, source=source,
                           browser_bind_hash=request.state.browser_bind_hash, **device_info(request), **fields)
    except ValueError:
        raise AuthDenied(locked()) from None
    return result["lease"]


def _local_session(store, fields):
    # Serialize the role decision with fencing and the local lease read.
    with store._lock:
        if not store.peer.is_auth_primary():
            return None
        return store.verify_admin_unlock_lease(**fields, allow_promoted=True), store.admin_state()


async def check_session(request, data):
    store = db.get_store()
    fields = lease_fields(data)
    local = await asyncio.to_thread(_local_session, store, fields)
    if local is None:
        result = await rpc(store, "verify_lease", **fields, allow_promoted=True)
        if not result:
            return
        lease = result["lease"]
        snapshot = result["snapshot"]
        state = {r["key"]: r["value"] for r in snapshot["system_settings"]}
        keys = snapshot["admin_passkeys"]
        state["has_passkey"] = "1" if keys else "0"
    else:
        lease, state = local
        keys = store.list_admin_passkeys()
    app = request.scope.get("app")
    auth_ctrl = getattr(getattr(app, "state", None), "admin_auth", None) if app is not None else None
    # Host scope limits which challenges can be offered, never whether MFA is required.
    configured = bool(methods(state))
    available = auth_ctrl.request_methods(request, state, keys) if auth_ctrl is not None else methods(state)
    if (lease and lease["lease_id"] == fields["lease_id"] and lease["admin_ver"] == fields["admin_ver"]
            and 0 <= fields["write_epoch"] <= lease["write_epoch"]
            and lease["browser_bind_hash"] == request.state.browser_bind_hash
            and int(state["admin_sessions_ver"]) == data["ver"] and (data["mfa"] == 1 or not configured)):
        request.state.admin_lease = lease
        request.state.admin_methods = available
        request.state.admin_2fa_configured = configured
        request.state.discord_bound = bool(state.get("admin_discord_id", "").strip())


async def active_lease(request, data, *, touch=False):
    if not data.get("lease_id") or "write_epoch" not in data:
        return None
    store = db.get_store()
    fields = lease_fields(data)
    if store.peer.is_auth_primary() and not touch:
        lease = store.verify_admin_unlock_lease(**fields, allow_promoted=True)
    else:
        if touch:
            fields.update(device_info(request))
        result = await rpc(store, "touch_lease" if touch else "verify_lease", **fields, allow_promoted=True)
        lease = result and result["lease"]
    if lease and lease["browser_bind_hash"] == request.state.browser_bind_hash:
        return lease
    return None


async def revoke(request, lease_id="", reason="manual_lock", *, portal_tok_hash=""):
    binding = request.state.browser_bind_hash
    if lease_id and reason == "portal_logout" and not getattr(request.state, "browser_cookie_valid", False):
        claims = request.app.state.admin_auth.read(request, PORTAL_LEASE, "portal_lease")
        if claims.get("lease_id") == lease_id:
            binding = claims["browser_bind_hash"]
    await rpc(db.get_store(), "revoke_lease", lease_id=lease_id,
              browser_bind_hash=binding, reason=reason, portal_tok_hash=portal_tok_hash)


async def redeem_ssh_sso(request, ticket, saved_exp):
    nonce = "ssh_sso:" + hashlib.sha256(ticket.encode()).hexdigest()
    result = await rpc(db.get_store(), "redeem_ssh_sso", nonce=nonce, saved_exp=saved_exp,
                       browser_bind_hash=request.state.browser_bind_hash, **device_info(request))
    lease = result.get("lease")
    if not isinstance(lease, dict) or lease.get("source") != "ssh_sso":
        raise AuthDenied(unavailable())
    return lease


async def redeem_bridge(request, ticket, direction):
    proof = discord_auth.verify_portal_bridge_ticket(ticket, direction)
    invalid = JSONResponse({"ok": False, "error": "invalid_bridge_ticket", "detail": "直通票据无效、已过期或已被使用"},
                           status_code=403, headers=BRIDGE_HEADERS)
    if not proof or proof["browser_bind_hash"] != request.state.browser_bind_hash:
        raise AuthDenied(invalid)
    store = db.get_store()
    try:
        result = await rpc(store, "consume_nonce", admin_ver=proof["admin_ver"], ticket=proof)
    except ValueError:
        raise AuthDenied(invalid) from None
    # The primary captures this snapshot under the same writer lock as nonce consumption.
    # Never authorize from a separate, potentially stale standby read.
    snapshot = result["snapshot"]
    settings = {r["key"]: r["value"] for r in snapshot["system_settings"]}
    lease = next((r for r in snapshot["admin_unlock_leases"] if r["lease_id"] == proof["lease_id"]), None)
    if (not lease or lease["revoked_at"] or lease["expires_at"] <= time.time()
            or lease_fields(lease) != lease_fields(proof) or proof["write_epoch"] != result["write_epoch"]
            or lease["browser_bind_hash"] != proof["browser_bind_hash"]
            or lease["discord_id"] not in ("", proof["did"])
            or settings.get("admin_discord_id", "").strip() != proof["did"]
            or not store.is_admin_discord(proof["did"])):
        raise AuthDenied(invalid)
    return proof, lease


class LeaseMiddleware:
    """Keep peer I/O outside synchronous gateway guards, including WebSocket handshakes."""

    def __init__(self, app, auth):
        self.app, self.auth = app, auth

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)
        path = scope["path"]
        if getattr(request.state, "public_state4_ok", False):
            return await self.app(scope, receive, send)
        admin_entry = (path.startswith(("/login", "/portal-", "/admin", "/__gateway", "/__zy/admin",
                                        "/api/token", "/auth/discord/admin-"))
                       or (path.rstrip("/") == "/auth/discord/callback"
                           and request.query_params.get("state", "").startswith("admin.")))
        entry = admin_entry or path in ("/", "/portal") or path.startswith(("/api/portal/", "/auth/discord/"))
        if not entry and path != "/auth/portal-bridge":
            return await self.app(scope, receive, send)

        browser = request.cookies.get("zy_browser_id", "")
        try:
            valid = len(unb64(browser, 43)) == 32
        except ValueError:
            valid = False
        request.state.browser_cookie_valid = valid
        if not valid:
            browser = secrets.token_urlsafe(32)
        request.state.browser_bind_hash = token_hash(browser)
        if admin_entry and request.cookies.get("gw_admin"):
            data = self.auth.read(request, "gw_admin", "session")
            if data.get("lease_id") and "write_epoch" in data:
                try:
                    await check_session(request, data)
                except AuthDenied:
                    request.state.auth_unavailable = True

        if valid or not entry or scope["type"] != "http":
            return await self.app(scope, receive, send)
        cookies = Response()
        self.auth.set_browser_cookie(request, cookies, browser)

        async def send_with_browser(message):
            if message["type"] == "http.response.start" and message["status"] not in (204, 404):
                message["headers"].append((b"set-cookie", cookies.headers["set-cookie"].encode("latin1")))
            await send(message)

        await self.app(scope, receive, send_with_browser)


class AdminAuth:
    """Gateway adapter. All durable state and replay checks belong to the selected store."""

    def __init__(self, gw):
        self.gw = gw
        app = gw.app
        app.state.admin_auth = self
        # Append inside the already registered PublicDomainGuard.
        app.user_middleware.append(Middleware(LeaseMiddleware, auth=self))
        app.add_exception_handler(AuthDenied, auth_error)
        app.get(PREFIX + "/session")(self.session)
        app.post(PREFIX + "/touch")(self.session)
        app.post(PREFIX + "/lock")(self.lock)
        app.post(PREFIX + "/devices/revoke")(self.revoke_devices)
        app.get(PREFIX + "/bridge-redeem")(self.bridge_redeem)
        app.get(PREFIX + "/public-options")(self.public_options)
        app.get(PREFIX + "/config")(self.config)
        app.get("/auth/discord/admin-login")(self.discord_start)
        app.get("/auth/discord/admin-bind")(self.discord_bind)
        app.get("/auth/discord/admin-callback")(self.discord_callback)
        app.delete(PREFIX + "/passkey/{cred_id}")(self.delete_key)
        for path in ("password", "discord", "revoke-sessions", "totp/setup", "totp/enable", "totp/disable",
                     "2fa/totp", "stepup/totp", "passkey/register/options", "passkey/register/verify",
                     "passkey/login/options", "passkey/login/verify", "stepup/passkey/options", "stepup/passkey/verify",
                     "passkey/stepup/options", "passkey/stepup/verify"):
            app.post(PREFIX + "/" + path)(self.post)

    def warm_public_guard(self):
        db.get_store()
        self.gw._admin_secret()
        portal_secret()

    async def verify_public_state4(self, request):
        browser = request.cookies.get("zy_browser_id", "")
        try:
            if len(unb64(browser, 43)) != 32:
                return False
        except ValueError:
            return False
        data = self.read(request, "gw_admin", "session")
        if (data.get("mfa") != 1 or not isinstance(data.get("lease_id"), str)
                or not data["lease_id"].strip() or type(data.get("ver")) is not int
                or type(data.get("write_epoch")) is not int or data["write_epoch"] < 0
                or not data.get("uid")):
            return False
        identity = portal_identity(request)
        if not identity or self.origin(request) != self.domains(request)[2]:
            return False
        fields = dict(**identity, browser_bind_hash=token_hash(browser), lease_id=data["lease_id"],
                      write_epoch=data["write_epoch"])
        # Never slide the idle deadline for a rejected cross-origin POST.
        touch = (request.scope.get("method") == "POST" and request.scope["path"] == PREFIX + "/touch"
                 and self.gw._check_admin_csrf(Request(request.scope)) is None)
        try:
            result = await rpc(db.get_store(), "verify_portal_admin", admin_ver=data["ver"], touch=touch,
                               **fields, **(device_info(request) if touch else {}))
        except AuthDenied:
            return False
        if not result or not result.get("lease") or not result.get("state"):
            return False
        state = result["state"]
        request.state.admin_lease = result["lease"]
        request.state.admin_session = data
        request.state.admin_state = state
        request.state.admin_methods = self.request_methods(request, state)
        request.state.admin_2fa_configured = bool(methods(state))
        request.state.discord_bound = bool(state.get("admin_discord_id", "").strip())
        request.state.browser_bind_hash = fields["browser_bind_hash"]
        request.state.portal_refresh = fields
        request.state.public_state4_ok = True
        return True

    def set_browser_cookie(self, request, resp, browser=None):
        browser = browser or request.cookies.get("zy_browser_id")
        if not browser or token_hash(browser) != request.state.browser_bind_hash:
            return  # LeaseMiddleware seeds a new binding once when absent or malformed.
        parent, admin, _, _ = self.domains(request)
        domain = "." + parent if parent and parent not in LOOPBACK and admin.endswith("." + parent) else None
        resp.set_cookie("zy_browser_id", browser, max_age=ADMIN_TRUSTED_LEASE_SECONDS, path="/", httponly=True,
                        samesite="lax", secure=bool(domain) or self.gw._is_https_request(request), domain=domain)

    def set_portal_lease(self, request, resp, lease, *, restore=False):
        now = time.time()
        ttl = max(1, int(lease["expires_at"] - now)) if restore else lease_seconds(lease["trusted"])
        token = sign(self.gw._admin_secret(), "portal_lease", int(lease["expires_at"]),
                     did=lease["discord_id"], sv=lease["portal_session_ver"],
                     browser_bind_hash=lease["browser_bind_hash"], **lease_fields(lease))
        cookie(resp, PORTAL_LEASE, token, ttl, self.gw._is_https_request(request))

    async def renew_cookies(self, request, resp, lease, *, bridge=False, portal=False):
        if lease["discord_id"]:
            self.set_portal_lease(request, resp, lease)
        if not bridge:
            self.set_browser_cookie(request, resp)
        session = self.read(request, "gw_admin", "session")
        matches = (session.get("lease_id") == lease["lease_id"] and session.get("ver") == lease["admin_ver"]
                   and 0 <= session.get("write_epoch", -1) <= lease["write_epoch"])
        if portal and (not matches or session.get("mfa") != 1):
            return
        prev_exp = stepup_until(request, self.gw._admin_secret()) if matches else 0
        await self.gw._issue_admin_cookie(resp, request=request, secure=self.gw._is_https_request(request),
                                          existing_lease=lease, mfa=bridge or bool(session.get("mfa")),
                                          trust_device=bool(lease["trusted"]), stepup=bool(prev_exp),
                                          stepup_exp=prev_exp or None)

    def origin(self, request):
        scheme = "https" if request.scope.get("scheme") == "wss" or self.gw._is_https_request(request) else "http"
        return f"{scheme}://{request.headers['host'].lower()}"

    def domains(self, request):
        """Return parent RP, admin host and the two exact origins for this deployment."""
        host = self.gw._host_of(request).rstrip(".").lower()
        origin = self.origin(request)
        if host in LOOPBACK:
            try:
                parsed = urlsplit(origin)
                if (parsed.username is not None or parsed.port == 0 or parsed.netloc != request.headers["host"].lower()
                        or "cf-connecting-ip" in request.headers or "cf-ray" in request.headers):
                    return "", "", "", ""
            except ValueError:
                return "", "", "", ""
            return host, host, origin, origin
        ec = getattr(self.gw, "edge_check", None)
        public = ec.public_base_url() if ec else db.get_store().get_setting("public_base_url", "").strip().rstrip("/").lower()
        try:
            pub_host = (urlsplit(public).hostname or "").rstrip(".").lower()
        except ValueError:
            pub_host = ""
        if (not public or pub_host in LOOPBACK) and host in getattr(ec, "PUBLIC_HOSTS", ("yunmaomao.org", "www.yunmaomao.org")):
            public = "https://yunmaomao.org"
        admin = (self.gw.GATEWAY_ADMIN_HOST or "").strip().rstrip(".").lower()
        if admin and (not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+", admin) or admin in LOOPBACK):
            return "", "", "", ""
        if not public and admin and origin == "https://" + admin:
            return admin, admin, "", origin
        try:
            parsed = urlsplit(public)
            parent = (parsed.hostname or "").rstrip(".").lower()
            if (not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+", parent)
                    or public != "https://" + parsed.netloc.lower() or parsed.username is not None
                    or parsed.port == 0 or parent in LOOPBACK):
                return "", "", "", ""
        except (AttributeError, ValueError):
            return "", "", "", ""
        if admin == "":
            if origin == public:
                return parent, "", public, ""
            return "", "", "", ""
        if admin == parent:
            return "", "", "", ""
        admin_origin = "https://" + admin
        if origin not in (public, admin_origin):
            return "", "", "", ""
        return parent, admin, public, admin_origin

    def key_groups(self, request, keys):
        parent, admin, _, _ = self.domains(request)
        parent_keys = [k for k in keys if parent and k["rp_id"] == parent]
        legacy = [k for k in keys if parent and k["rp_id"] != parent
                  and (not admin or not k["rp_id"] or k["rp_id"] == admin)]
        return parent_keys, legacy

    def usable_rp_ids(self, request):
        parent, admin, public, admin_origin = self.domains(request)
        origin = self.origin(request)
        if parent in LOOPBACK:
            return [self.gw._host_of(request).rstrip(".").lower()]
        if origin == public or not admin:
            return [parent] if parent else []
        if origin == admin_origin != public:
            return [parent, admin, ""]
        return []

    def request_methods(self, request, state, keys=None):
        keys = db.get_store().list_admin_passkeys() if keys is None else keys
        usable = set(self.usable_rp_ids(request))
        scoped = dict(state, has_passkey="1" if any(k.get("rp_id", "") in usable for k in keys) else "0")
        return methods(scoped)

    def metadata(self, request, state, keys):
        parent_keys, legacy = self.key_groups(request, keys)
        lease = request.state.admin_lease if self.gw._admin_cookie_ok(request) else {}
        return dict(parent_rp_id=self.domains(request)[0], has_parent_passkey=bool(parent_keys),
                    has_legacy_passkey=bool(legacy), discord_bound=bool(state["admin_discord_id"]),
                    lease_expires_at=lease.get("expires_at", 0.0))

    def portal_location(self, request):
        parent, _, public, _ = self.domains(request)
        same = parent in LOOPBACK or bool(public and self.origin(request) == public)
        return dict(same_origin_portal=same, portal_url="/portal" if same else public + "/portal")

    async def session(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        lease = request.state.admin_lease
        if request.method == "POST" and not getattr(request.state, "public_state4_ok", False):
            lease = await active_lease(request, lease, touch=True)
            if not lease:
                return locked()
        resp = success(lease_expires_at=lease["expires_at"], remaining_seconds=max(0, int(lease["expires_at"]-time.time())),
                       discord_bound=request.state.discord_bound, **self.portal_location(request))
        if request.method == "POST":
            await self.renew_cookies(request, resp, lease)
        return resp

    async def lock(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        return await self.gw.gateway_logout(request)

    async def bridge_redeem(self, request: Request, ticket: str = ""):
        parent, _, _, admin_origin = self.domains(request)
        if (not parent or not admin_origin or not self.gw._is_admin_entry(request, check_cookie=False)
                or self.origin(request) != admin_origin):
            return missing()
        if is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers=BRIDGE_HEADERS)
        proof, lease = await redeem_bridge(request, ticket, "portal_to_admin")
        request.state.redeemed_lease = lease
        resp = RedirectResponse("/admin/zy?tab=" + proof["target_tab"], 302, headers=BRIDGE_HEADERS)
        await self.gw._issue_admin_cookie(resp, request=request, secure=self.gw._is_https_request(request),
                                          mfa=True, ver=lease["admin_ver"], existing_lease_id=lease["lease_id"],
                                          stepup=False)
        return resp

    def read(self, request, name, purpose):
        return read_token(self.gw._admin_secret(), request.cookies.get(name, ""), purpose)

    def ticket(self, resp, request, cookie_name, purpose, **fields):
        value = sign(self.gw._admin_secret(), purpose, int(time.time())+300, **fields)
        cookie(resp, cookie_name, value, 300, self.gw._is_https_request(request))

    async def first_factor(self, request, state, via, trust, *, legacy_portal=False):
        ver = int(state["admin_sessions_ver"])
        configured = bool(methods(state))
        available = self.request_methods(request, state)
        if configured and not available:
            if via == "discord":
                return self.oauth_error(request, "当前访问域名无可用的二步验证凭据")
            return JSONResponse({"success": False, "code": "no_usable_2fa_for_host",
                                 "message": "当前访问域名无可用的二步验证凭据，请通过主域或本机 SSH 回环票据进入"},
                                status_code=409, headers=NO_STORE)
        if via == "discord":
            resp = RedirectResponse("/login?pre_2fa=1" if available else "/admin", 302, headers=NO_STORE)
        elif available:
            resp = success(requires_2fa=True, methods=available)
        else:
            resp = success(requires_2fa=False, uid=1)
        if available:
            self.ticket(resp, request, "gw_pre2fa", "pre2fa", ver=ver, via=via, trust=trust,
                        origin=self.origin(request), discord_id=state["admin_discord_id"] if via == "discord" else "")
        else:
            await self.gw._issue_admin_cookie(resp, request=request, source="portal_token" if legacy_portal else via,
                                              secure=self.gw._is_https_request(request), ver=ver,
                                              trust_device=trust)
        return resp

    async def refresh(self, request, resp, ver, *, trust=None, mfa=True, verified=False, source="refresh",
                      stepup: bool | None = None):
        previous = stepup_until(request, self.gw._admin_secret()) if stepup is None else None
        lease = getattr(request.state, "refreshed_lease", None)
        public = getattr(request.state, "public_state4_ok", False)
        if lease is None and (public or not verified):
            url = "/portal" if public else "/login?locked=1"
            locked_resp = (RedirectResponse(url, 302, headers=NO_STORE) if isinstance(resp, RedirectResponse)
                           else success(admin_locked=True, redirect_url=url))
            return clear_admin_cookies(locked_resp, self.gw._is_https_request(request))
        if lease is not None:
            if public:
                self.set_portal_lease(request, resp, lease)
            else:
                self.set_browser_cookie(request, resp)
            trust = bool(lease["trusted"])
        await self.gw._issue_admin_cookie(resp, request=request, secure=self.gw._is_https_request(request),
                                          ver=ver, trust_device=trust, mfa=mfa, source=source, existing_lease=lease,
                                          stepup=(verified or bool(previous)) if stepup is None else stepup,
                                          stepup_exp=None if verified else previous)
        if stepup is False:
            resp.delete_cookie("gw_stepup", path="/", secure=self.gw._is_https_request(request), httponly=True)
        return resp

    def require_stepup(self, request):
        available = getattr(request.state, "admin_methods", None)
        if available is None:
            return session_denied(request)
        configured = getattr(request.state, "admin_2fa_configured", bool(available))
        if configured and not stepup_until(request, self.gw._admin_secret()):
            return JSONResponse({"error": "stepup_required", "message": "高危操作需要二次验证（Passkey 或 6 位动态码）",
                                 "methods": available}, status_code=428, headers=NO_STORE)
        return None

    def public_entry(self, request):
        if (ec := getattr(self.gw, "edge_check", None)) and ec.is_public_host(request):
            return False
        return (self.gw._is_admin_entry(request, check_cookie=False) or
                (self.gw._is_portal_login_allowed(request) and
                 self.read(request, "gw_pre2fa", "pre2fa").get("origin") == self.origin(request)))

    async def public_options(self, request: Request):
        if not self.public_entry(request):
            return missing()
        state = await auth_state(db.get_store())
        configured = bool(methods(state))
        keys = db.get_store().list_admin_passkeys()
        available = self.request_methods(request, state, keys)
        resp = JSONResponse(dict(has_passkey="passkey" in available, has_totp="totp" in available,
                                 has_discord_admin=bool(state["admin_discord_id"]), two_fa_enabled=configured,
                                 discord_login_url="/auth/discord/admin-login",
                                 **self.metadata(request, state, keys)), headers=NO_STORE)
        ctx = (request.cookies.get("zy_admin_oauth_ctx") or "").strip()
        if not (16 <= len(ctx) <= 128 and ctx.isascii()):
            cookie(resp, "zy_admin_oauth_ctx", secrets.token_urlsafe(24), 86400 * 30, self.gw._is_https_request(request))
        return resp

    async def config(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        store = db.get_store()
        state = await auth_state(store, request)
        keys = store.list_admin_passkeys()
        configured = bool(methods(state))
        available = self.request_methods(request, state, keys)
        from .identity import member_token
        admin_ref = f"@{state['admin_discord_username']}" if state["admin_discord_username"] else (member_token(state["admin_discord_id"]) if state["admin_discord_id"] else "")
        return JSONResponse(dict(
            admin_host=self.domains(request)[1] or self.gw.GATEWAY_ADMIN_HOST or self.gw._host_of(request),
            has_custom_password=bool(state["admin_password_hash"]), **self.portal_location(request),
            admin_discord_id=admin_ref,
            admin_discord_username=state["admin_discord_username"], totp_enabled="totp" in available,
            passkeys=keys, two_fa_active=configured, **self.metadata(request, state, keys),
            stepup_valid_until=stepup_until(request, self.gw._admin_secret()),
            devices=(await rpc(store, "get_devices", current_browser_hash=request.state.browser_bind_hash))["devices"],
            trusted_sessions_ver=int(state["admin_sessions_ver"])), headers=NO_STORE)

    async def revoke_devices(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        try:
            body = await request.json()
            mode, target = body.get("mode"), body.get("device_id", "")
            if mode not in ("single", "others", "all") or (
                    mode == "single" and not re.fullmatch("[a-fA-F0-9]{16}", target)):
                raise ValueError()
        except (ValueError, AttributeError, TypeError, RecursionError):
            return failure("无效的注销模式或设备编号", 400)
        result = await rpc(db.get_store(), "revoke_devices", mode=mode, target_device_id=target,
                           current_browser_hash=request.state.browser_bind_hash,
                           caller=lease_fields(request.state.admin_lease))
        if result.get("admin_locked"):
            url = "/portal" if getattr(request.state, "public_state4_ok", False) else "/login?locked=1"
            return clear_admin_cookies(success(ok=True, admin_locked=True, redirect_url=url),
                                       self.gw._is_https_request(request))
        return success(ok=True, revoked_count=result["revoked_count"], devices=result["devices"])

    async def delete_key(self, request: Request, cred_id: str):
        if deny := self.gw._require_admin_api(request) or self.require_stepup(request):
            return deny
        # SSH recovery can elevate a session with only out-of-scope credentials.
        # Require enrollment before deleting those keys, too.
        if request.state.admin_2fa_configured and not request.state.admin_methods:
            return _last_2fa_protected()
        store = db.get_store()
        try:
            ver = await change(store, request.state.admin_lease["admin_ver"], remove_key=cred_id, bump=True, request=request,
                               refresh_request=request)
        except ValueError:
            return failure("Passkey 不存在", 404)
        return await self.refresh(request, success(), ver)

    async def post(self, request: Request):
        route = request.scope["route"].path.removeprefix(PREFIX + "/")
        route = route.replace("passkey/stepup/", "stepup/passkey/")
        public = route in ("2fa/totp", "passkey/login/options", "passkey/login/verify")
        gw = self.gw
        if public:
            if not self.public_entry(request):
                return missing()
            if not same_origin_write(request, self.origin(request)):
                return failure("拒绝跨源请求", 403)
        elif deny := gw._require_admin_api(request):
            return deny
        rate = gw._client_ip(request) + ":admin-mfa"
        if gw._login_blocked(rate):
            return failure("验证次数过多，请稍后重试", 429)
        if public and route.endswith("/options"):
            bucket = rate + ":options"
            if gw._login_blocked(bucket):
                return failure("请求次数过多，请稍后重试", 429)
            gw._login_fail(bucket)
        try:
            raw = await request.body()
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            return failure("请求格式错误", 400)
        store = db.get_store()
        state = await auth_state(store, request)
        ver = int(state["admin_sessions_ver"])
        if not public and request.state.admin_lease["admin_ver"] != ver:
            return locked()
        if route.startswith("passkey/register/") and not stepup_until(request, gw._admin_secret()):
            lease = request.state.admin_lease
            # Permit first enrollment after a recent standalone login without granting elevation.
            bootstrap = (not methods(state) and lease["source"] in ("password", "discord")
                         and time.time() < lease["created_at"] + ADMIN_STEPUP_SECONDS)
            if not bootstrap:
                return JSONResponse({"error": "stepup_required", "methods": self.request_methods(request, state)},
                                    status_code=428, headers=NO_STORE)
        if not public and not route.startswith("stepup/") and route != "revoke-sessions":
            if deny := self.require_stepup(request):
                return deny
        try:
            if "passkey/" in route or route in ("2fa/totp", "stepup/totp", "totp/enable"):
                resp = await self.factor(request, route, body, store, state, ver)
            else:
                resp = await self.manage(request, route, body, store, state, ver)
        except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature, OverflowError, RecursionError):
            gw._login_fail(rate)
            resp = failure()
        if route.endswith("/verify"):
            resp.delete_cookie("gw_wa_chal", secure=gw._is_https_request(request), httponly=True)
        if resp.status_code == 200 and route.endswith(("/totp", "/verify", "/enable")):
            gw._login_success(rate)
            gw._login_success(rate + ":options")
            if public:
                resp.delete_cookie("gw_pre2fa", secure=gw._is_https_request(request), httponly=True)
        return resp

    async def manage(self, request, route, body, store, state, ver):
        configured = bool(methods(state))
        elevated = bool(stepup_until(request, self.gw._admin_secret()))
        if route == "password":
            password = body.get("new_password")
            if not isinstance(password, str) or not 10 <= len(password) <= 4096:
                return failure("密码长度须为 10 至 4096 个字符", 400)
            encoded = state["admin_password_hash"]
            if not elevated and not await asyncio.to_thread(
                verify_password, body.get("current_password", ""), encoded, "" if encoded else self.gw._admin_password()
            ):
                raise ValueError("incorrect password")
            digest = await asyncio.to_thread(hash_password, password)
            ver = await change(store, ver, {"admin_password_hash": digest}, bump=True, request=request, refresh_request=request)
            return await self.refresh(request, success(), ver, mfa=configured)
        if route == "discord":
            from .identity import resolve
            try:
                target_raw = body.get("target") or body.get("member_ref") or body.get("admin_discord_id") or body.get("public_code") or ""
                # An explicit empty binding unlinks Discord. Missing fields are invalid.
                unlink = any(body.get(k) == "" for k in ("target", "member_ref", "admin_discord_id", "public_code"))
                did = "" if unlink and not target_raw else resolve(store, target_raw)
            except ValueError as exc:
                return failure(str(exc), 400)
            if did and not re.fullmatch(r"[1-9][0-9]{0,19}", did):
                return failure("Discord ID 格式错误", 400)
            name = str(body.get("admin_discord_username") or "").strip()[:128] if did else ""
            if did and not name:
                u = store.get_discord_user(did)
                if u:
                    name = u.get("username") or ""
            ver = await change(store, ver, {"admin_discord_id": did, "admin_discord_username": name},
                               request=request, refresh_request=request)
            return await self.refresh(request, success(), ver, mfa=configured)
        if route == "totp/setup":
            setup = totp_setup()
            enc = token_crypto.encrypt_secret(setup["secret"], aad=TOTP_AAD)
            await change(store, ver, {"admin_totp_pending_enc": enc}, request=request)
            return JSONResponse(setup, headers=NO_STORE)
        if route == "totp/disable":
            ver = await change(store, ver, {"admin_totp_secret_enc": "", "admin_totp_pending_enc": ""},
                               bump=True, request=request, refresh_request=request)
            return await self.refresh(request, success(), ver, mfa=configured)
        if route == "revoke-sessions":
            ver = await change(store, ver, bump=True, request=request, refresh_request=request)
            # Revocation alone is never proof of another factor.
            return await self.refresh(request, success(trusted_sessions_ver=ver), ver,
                                      mfa=configured, stepup=False)
        return missing()

    @staticmethod
    def valid_rp(origin, public, admin_origin, purpose, scope):
        if origin == public:
            # Only verified loopback requests have two identical, nonempty origins.
            if purpose == "wa_login":
                return bool(public) and public == admin_origin and scope == "parent"
            return purpose in ("wa_portal", "wa_stepup", "wa_reg") and scope == "parent"
        if purpose == "wa_portal":
            return origin == public and scope == "parent"
        return (origin == admin_origin and scope in ("parent", "admin_host")
                and (purpose != "wa_reg" or scope == "parent"))

    def passkey_options(self, request, body, store, ver, purpose, binding):
        parent, admin, public, admin_origin = self.domains(request)
        portal = purpose == "wa_portal"
        register = purpose == "wa_reg"
        origin = self.origin(request)
        parent_keys, legacy = self.key_groups(request, store.list_admin_passkeys())
        default_parent = register or portal or parent_keys or origin != admin_origin
        scope = body.get("rp_scope", "parent" if default_parent else "admin_host")
        if not parent or not self.valid_rp(origin, public, admin_origin, purpose, scope):
            return failure("无效的 RP 范围或来源", 400)
        keys = parent_keys if scope == "parent" else legacy
        fields = dict(ver=ver, chal=secrets.token_urlsafe(32), origin=origin, admin_host=admin,
                      rp_id=parent if scope == "parent" else admin, rp_scope=scope, admin_tok_hash=binding)
        attachment = body.get("attachment") or ("platform" if register else "")
        if attachment not in ("", "platform", "cross-platform"):
            return failure("无效的验证器类型", 400)
        if register:
            fields.update(attachment=attachment, name=str(body.get("name") or "Passkey").strip()[:80] or "Passkey")
        else:
            if attachment:
                keys = [k for k in keys if k["attachment"] == attachment]
                fields["filter_attachment"] = attachment
            if not keys:
                return failure("尚未注册匹配的 Passkey", 400)
        platform = attachment == "platform" if register else all(k["attachment"] == "platform" for k in keys)
        fields["uv"] = "required" if platform else "preferred"
        ticket = sign(self.gw._admin_secret(), purpose, int(time.time()) + 300, **fields)
        resp = JSONResponse(dict(options(keys, fields, register), challenge_ticket=ticket, rp_scope=scope,
                                 has_legacy_fallback=bool(legacy and scope == "parent" and not portal
                                                          and not register and origin == admin_origin)),
                            headers=NO_STORE)
        cookie(resp, "gw_wa_chal", ticket, 300, self.gw._is_https_request(request))
        return resp

    def challenge(self, request, body, ver, purpose, binding):
        raw = body.get("challenge_ticket", request.cookies.get("gw_wa_chal", ""))
        ticket = read_token(self.gw._admin_secret(), raw, purpose)
        parent, admin, public, admin_origin = self.domains(request)
        scope = ticket.get("rp_scope")
        if (not parent or not self.valid_rp(self.origin(request), public, admin_origin, purpose, scope)
                or ticket["origin"] != self.origin(request)
                or ticket["admin_host"] != admin or ticket["rp_id"] != (parent if scope == "parent" else admin)
                or ticket["ver"] != ver or ticket["admin_tok_hash"] != binding):
            raise ValueError("invalid challenge")
        return ticket

    async def factor(self, request, route, body, store, state, ver):
        pre = self.read(request, "gw_pre2fa", "pre2fa")
        origin = self.origin(request)
        if (pre.get("ver") != ver or pre.get("origin") != origin or
                (pre.get("via") == "discord" and pre.get("discord_id") != state["admin_discord_id"])):
            pre = {}
        session = request.cookies.get("gw_admin", "")
        stepup = route.startswith("stepup/")
        register = route.startswith("passkey/register/")
        secure = self.gw._is_https_request(request)
        result = {}
        if "passkey/" in route:
            purpose = "wa_reg" if register else "wa_stepup" if stepup else "wa_login"
            binding = token_hash(session) if register or stepup else ""
            if route.endswith("/options"):
                return self.passkey_options(request, body, store, ver, purpose, binding)
            ticket = self.challenge(request, body, ver, purpose, binding)
            if register:
                key = registration(body["credential"], ticket)
                ver = await change(store, ver, add_key=key, bump=True, ticket=ticket, request=request, refresh_request=request)
                result["passkey"] = next(k for k in store.list_admin_passkeys() if k["id"] == key["id"])
            else:
                await change(store, ver, ticket=ticket, pre_ticket=pre if not stepup else None,
                             assertion=assertion(store, body["credential"], ticket), request=request)
        else:
            enable = route == "totp/enable"
            if route == "2fa/totp" and not pre:
                raise ValueError("missing first factor")
            field = "admin_totp_pending_enc" if enable else "admin_totp_secret_enc"
            encrypted = state[field]
            secret = token_crypto.decrypt_secret(encrypted, aad=TOTP_AAD)
            step = verify_totp(secret, body.get("code"))
            changes = {"admin_totp_secret_enc": encrypted, "admin_totp_pending_enc": ""} if enable else {}
            ver = await change(store, ver, changes, otp=(field, encrypted, step), bump=enable,
                               request=request, refresh_request=request if enable else None,
                               ticket=pre if route == "2fa/totp" else None)
        if stepup:
            exp = int(time.time()) + ADMIN_STEPUP_SECONDS
            resp = success(stepup_valid_until=exp)
            issue_stepup(resp, self.gw._admin_secret(), session, secure, exp)
            return resp
        verified = route in ("2fa/totp", "passkey/login/verify")
        trust = verified and body.get("trust_device", pre.get("trust")) is True
        return await self.refresh(request, success(**result), ver, trust=trust, verified=verified, source=route)


    async def discord_start(self, request: Request, trust_device: bool = False):
        if not self.public_entry(request):
            return missing()
        return await self.start_oauth(request, "admin_login", trust_device)

    async def discord_bind(self, request: Request):
        if deny := self.gw._require_admin_api(request) or self.require_stepup(request):
            if "text/html" in (request.headers.get("accept") or "").lower():
                if deny.status_code == 428:
                    target = "/admin/zy" if getattr(request.state, "public_state4_ok", False) else "/admin"
                    return RedirectResponse(target + "?tab=admin-security&error=" + quote("请先完成二次验证后再绑定 Discord"),
                                            302, headers=NO_STORE)
                if deny.status_code == 401:
                    return self.oauth_error(request, "登录已过期，请重新登录")
            return deny
        return await self.start_oauth(request, "admin_bind", False)

    def oauth_error(self, request, message):
        if (ec := getattr(self.gw, "edge_check", None)) and ec.is_public_host(request):
            target = ("/admin/zy?tab=admin-security&error=" + quote(message)
                      if self.gw._admin_cookie_ok(request) else "/portal")
            return RedirectResponse(target, 302, headers=NO_STORE)
        return RedirectResponse("/login?error=" + quote(message), 302, headers=NO_STORE)

    def callback_url(self, request):
        if getattr(request.state, "public_state4_ok", False):
            return self.domains(request)[2] + "/auth/discord/callback"
        local = self.gw._host_of(request) in ("127.0.0.1", "localhost", "::1")
        return self.origin(request) + ("/auth/discord/callback" if local else "/auth/discord/admin-callback")

    async def start_oauth(self, request, mode, trust):
        store = db.get_store()
        state = await auth_state(store, request)
        cid = store.get_setting("discord_client_id")
        if not cid or not store.get_setting("discord_client_secret"):
            return self.oauth_error(request, "尚未配置 Discord OAuth2")
        if mode == "admin_login" and not state["admin_discord_id"]:
            return self.oauth_error(request, "尚未绑定管理员 Discord 账号")
        uri = self.callback_url(request)
        binding = secrets.token_urlsafe(32)
        ctx = (request.cookies.get("zy_admin_oauth_ctx") or "").strip()
        has_ctx = 16 <= len(ctx) <= 128 and ctx.isascii()
        if not has_ctx:
            ctx = secrets.token_urlsafe(24)
        signed = sign(self.gw._admin_secret(), "discord", int(time.time())+300, mode=mode,
                      trust=trust, ver=int(state["admin_sessions_ver"]), redirect_uri=uri,
                      binding=token_hash(binding), ctx_hash=token_hash(ctx),
                      admin_tok_hash=token_hash(request.cookies.get("gw_admin", "")) if mode == "admin_bind" else "")
        oauth_state = "admin." + signed
        url = get_discord_authorize_url() + "?" + urlencode(dict(client_id=cid, redirect_uri=uri,
            response_type="code", scope="identify", state=oauth_state))
        resp = RedirectResponse(url, 302, headers=NO_STORE)
        if not has_ctx:
            cookie(resp, "zy_admin_oauth_ctx", ctx, 86400 * 30, self.gw._is_https_request(request))
        cookie(resp, "zy_admin_oauth_" + token_hash(oauth_state), binding, 300, self.gw._is_https_request(request))
        return resp

    async def discord_callback(self, request: Request, code: str = "", state: str = "", error: str = ""):
        gw = self.gw
        if not gw._is_admin_entry(request):
            return missing()
        if is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers=NO_STORE)
        name = "zy_admin_oauth_" + token_hash(state)
        ticket = read_token(gw._admin_secret(), state.removeprefix("admin."), "discord")
        public = getattr(request.state, "public_state4_ok", False)
        if public and ticket.get("mode") != "admin_bind":
            return missing()
        uri = self.callback_url(request)
        cookie_ok = hmac.compare_digest(ticket.get("binding", ""), token_hash(request.cookies.get(name, ""))) or (
            bool(ticket.get("ctx_hash"))
            and hmac.compare_digest(ticket["ctx_hash"], token_hash(request.cookies.get("zy_admin_oauth_ctx", "")))
        )
        if (error or not code.strip() or ticket.get("redirect_uri") != uri
                or self.origin(request) + request.url.path != uri
                or not cookie_ok):
            return self.oauth_error(request, "授权已失效")
        binding = ticket["mode"] == "admin_bind"
        if binding:
            if deny := gw._require_admin_api(request):
                if "text/html" in (request.headers.get("accept") or "").lower() and deny.status_code == 401:
                    return self.oauth_error(request, "登录已过期，请重新登录")
                return deny
            if ticket["admin_tok_hash"] != token_hash(request.cookies.get("gw_admin", "")):
                return self.oauth_error(request, "会话已变更")
        store = db.get_store()
        if gw._client is None:
            return self.oauth_error(request, "网关尚未就绪")
        try:
            await change(store, ticket["ver"], ticket=ticket, request=request)
            client = gw._client
            response = await client.post(get_discord_api_base() + "/oauth2/token", data={
                "client_id": store.get_setting("discord_client_id"),
                "client_secret": store.get_setting("discord_client_secret"),
                "grant_type": "authorization_code", "code": code, "redirect_uri": uri,
            }, timeout=12.0)
            if response.status_code != 200:
                raise ValueError()
            token = response.json()["access_token"]
            response = await client.get(get_discord_api_base() + "/users/@me",
                                        headers={"Authorization": f"Bearer {token}"}, timeout=10.0)
            if response.status_code != 200:
                raise ValueError()
            user = response.json()
            did = str(user["id"])
            if not re.fullmatch(r"[1-9][0-9]{0,19}", did):
                raise ValueError()
            current = await auth_state(store, request)
            if int(current["admin_sessions_ver"]) != ticket["ver"]:
                raise ValueError()
            if binding:
                ver = await change(store, ticket["ver"], {"admin_discord_id": did,
                    "admin_discord_username": str(user.get("username") or "")[:128]}, request=request, refresh_request=request)
                target = "/admin/zy" if public else "/admin"
                resp = RedirectResponse(target + "?tab=admin-security&discord_bound=1", 302, headers=NO_STORE)
                resp = await self.refresh(request, resp, ver, mfa=bool(methods(current)))
            elif hmac.compare_digest(did.encode(), current["admin_discord_id"].encode()):
                resp = await self.first_factor(request, current, "discord", ticket["trust"])
            else:
                logging.getLogger(__name__).warning("Admin Discord identity mismatch from %s", gw._client_ip(request))
                resp = self.oauth_error(request, "非授权管理员Discord账号")
        except (ValueError, AttributeError, TypeError, KeyError, httpx.HTTPError):
            resp = self.oauth_error(request, "Discord 授权验证失败")
        except AuthDenied:
            if not public:
                raise
            resp = RedirectResponse("/portal", 302, headers=NO_STORE)
        resp.delete_cookie(name, secure=gw._is_https_request(request), httponly=True)
        return resp
