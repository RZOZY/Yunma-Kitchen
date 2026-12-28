"""Discord OAuth2 authentication with zero-Bot guild + role verification & silent re-verification.

Core design (aligned with casino.soliumbra.com + Yunma-Kitchen anti-scalper architecture):
1. Uses OAuth2 scope `identify guilds.members.read` to inspect `/users/@me/guilds/{guild_id}/member`
   directly with the user's Bearer token — verifying server membership, Membership Screening (`pending`),
   active mute/timeout (`communication_disabled_until`), required/blocked Role IDs, and automatic
   Role -> Quota Tier mapping WITHOUT needing any Bot inside the community server.
2. Single-use server-side OAuth `state` nonce pool + per-IP login rate limiter to prevent script replay.
3. Encrypted OAuth `refresh_token` persistence + per-user `asyncio.Lock` silent background re-verification
   so users who leave the server or lose required roles have their key & session revoked automatically,
   while transient Discord network/5xx errors fail open without false bans.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

from .db import ZyStore, get_store
from ._db.standing import PermanentBanError, PreBlacklistError
from .identity import _AVATAR, _AVATAR_TTL, _fetch_avatar
from .rate_limit import SlidingWindowRateLimiter
from .token_crypto import get_portal_secret

def get_discord_api_base() -> str:
    return (
        os.getenv("ZY_DISCORD_API_BASE", "").strip()
        or os.getenv("DISCORD_API_BASE", "").strip()
        or "https://discord.com/api/v10"
    ).rstrip("/")


def get_discord_authorize_url() -> str:
    return (
        os.getenv("ZY_DISCORD_OAUTH_AUTHORIZE_URL", "").strip()
        or os.getenv("ZY_DISCORD_AUTHORIZE_URL", "").strip()
        or os.getenv("DISCORD_AUTHORIZE_URL", "").strip()
        or "https://discord.com/oauth2/authorize"
    )


DISCORD_API_BASE = get_discord_api_base()
DISCORD_AUTHORIZE_URL = get_discord_authorize_url()
DISCORD_OAUTH_SCOPE = "identify guilds.members.read"
PORTAL_COOKIE_NAME = "zy_portal_session"

# Per-IP login initiation rate limiter (15 attempts / 60s per IP)
LOGIN_IP_LIMITER = SlidingWindowRateLimiter(window_seconds=60.0)
DEFAULT_LOGIN_RPM_PER_IP = 15

# Transient failure backoff when Discord is unreachable/5xx/429 during silent reverify
TRANSIENT_REVERIFY_BACKOFF_SECONDS = 900.0
EVICTION_REASONS = frozenset({
    "role_required", "role_blocked", "not_in_guild", "guild_pending", "guild_muted", "oauth_revoked",
})


@dataclass
class GuildAuthResult:
    allowed: bool
    guild_id: str = ""
    roles: list[str] = field(default_factory=list)
    tier_id: str = "default"
    reason_code: str = ""
    reason: str = ""
    transient_error: bool = False
    primary_role: dict[str, str] | None = None


@dataclass
class OAuthOutcome:
    ok: bool
    reason_code: str
    message: str
    user: dict[str, Any] | None = None
    key_row: dict[str, Any] | None = None


@dataclass
class ReverifyOutcome:
    ok: bool
    active: bool
    reason_code: str = ""
    message: str = ""
    skipped: bool = False
    transient_error: bool = False
    user: dict[str, Any] | None = None


class GuildAuthProvider(Protocol):
    async def verify_membership(
        self,
        *,
        client: httpx.AsyncClient,
        access_token: str,
        discord_id: str,
        allowed_guild_ids: list[str],
        store: ZyStore,
    ) -> GuildAuthResult: ...


def parse_id_list(raw: str) -> list[str]:
    out: list[str] = []
    for part in str(raw or "").replace("\n", ",").replace(" ", ",").split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def parse_allowed_guild_ids(raw: str) -> list[str]:
    return parse_id_list(raw)


def _parse_iso_ts(raw: Any) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return None


def _evaluate_member_object(
    member: dict[str, Any],
    *,
    guild_id: str,
    store: ZyStore,
    discord_id: str = "",
) -> GuildAuthResult:
    """Validate Membership Screening, timeout/mute, blocked roles, required roles, and resolve tier."""
    gname = store.get_setting("discord_guild_name", "类脑服务器") or "类脑服务器"

    if bool(member.get("pending", False)):
        return GuildAuthResult(
            allowed=False,
            guild_id=guild_id,
            reason_code="guild_pending",
            reason=f"你的账号尚未完成「{gname}」入群规则筛查，请先在 Discord 内完成验证后再登录。",
        )

    muted_until = _parse_iso_ts(member.get("communication_disabled_until"))
    if muted_until is not None and muted_until > time.time():
        return GuildAuthResult(
            allowed=False,
            guild_id=guild_id,
            reason_code="guild_muted",
            reason=f"你的账号在「{gname}」当前处于禁言处罚期，暂无法进入门户。",
        )

    roles = [str(r).strip() for r in (member.get("roles") or []) if str(r).strip()]
    gate = store.role_gate()
    rejection = store.evaluate_role_gate(roles, gate)
    if rejection and not store.is_admin_discord(discord_id):
        reason = (f"你的「{gname}」身份组当前受限，无法领取或使用小锅饭饭票。"
                  if rejection == "role_blocked" else
                  f"你的账号尚未获得「{gname}」要求的社区验证身份组，请先在群内完成验证后再登录。")
        return GuildAuthResult(False, guild_id=guild_id, roles=roles, reason_code=rejection, reason=reason)

    tiers = store.list_tiers()
    role_to_tier = {
        str(t["discord_role_id"]).strip(): t
        for t in tiers
        if t.get("discord_role_id")
    }
    matched = [role_to_tier[r] for r in roles if r in role_to_tier]
    matched.sort(key=lambda t: int(t.get("priority", 100)))
    chosen_tier = matched[0]["id"] if matched else "default"

    return GuildAuthResult(
        allowed=True,
        guild_id=guild_id,
        roles=roles,
        tier_id=chosen_tier,
        primary_role=store.resolve_primary_role(roles, gate["roles"]),
    )


class OAuthGuildMemberReadProvider:
    """Zero-Bot verification via `GET /users/@me/guilds/{guild_id}/member` (`guilds.members.read`).

    Gracefully falls back to `GET /users/@me/guilds` ONLY when an older `identify guilds` token
    without `guilds.members.read` is encountered AND no role restrictions are configured.
    """

    async def verify_membership(
        self,
        *,
        client: httpx.AsyncClient,
        access_token: str,
        discord_id: str,
        allowed_guild_ids: list[str],
        store: ZyStore,
    ) -> GuildAuthResult:
        gname = store.get_setting("discord_guild_name", "类脑服务器") or "类脑服务器"
        if not allowed_guild_ids:
            return GuildAuthResult(allowed=True, guild_id="", tier_id="default")

        headers = {"Authorization": f"Bearer {access_token}"}
        last_rejection: GuildAuthResult | None = None
        saw_transient = False

        for gid in allowed_guild_ids:
            try:
                resp = await client.get(
                    f"{get_discord_api_base()}/users/@me/guilds/{gid}/member",
                    headers=headers,
                    timeout=15.0,
                )
            except Exception as exc:
                saw_transient = True
                last_rejection = GuildAuthResult(
                    allowed=False,
                    reason_code="discord_api_error",
                    reason=f"连接 Discord 核验群成员信息超时（{str(exc)[:80]}），请稍后重试。",
                    transient_error=True,
                )
                continue

            if resp.status_code == 200:
                try:
                    member = resp.json()
                except ValueError:
                    member = None
                if not isinstance(member, dict) or not isinstance(member.get("roles"), list):
                    saw_transient = True
                    continue
                eval_res = _evaluate_member_object(member, guild_id=gid, store=store, discord_id=discord_id)
                if eval_res.allowed:
                    return eval_res
                last_rejection = eval_res
                continue

            if resp.status_code == 404:
                # Check if user isn't in guild OR if test/legacy mock only implements /users/@me/guilds
                body_json = {}
                try:
                    body_json = resp.json() if resp.content else {}
                except Exception:
                    body_json = {}
                if not body_json:
                    # Probe legacy /users/@me/guilds fallback when no role rules are enforced
                    gate = store.role_gate()
                    if (not store.evaluate_role_gate([], gate)
                            and not any(r["access"] == "blocked" for r in gate["roles"])):
                        legacy = await _try_legacy_guilds_list(client, headers, allowed_guild_ids, gname)
                        if legacy is not None:
                            return legacy
                        saw_transient = True
                continue

            if resp.status_code in (401, 403):
                return GuildAuthResult(
                    allowed=False,
                    reason_code="oauth_revoked",
                    reason="Discord 授权范围不足或已失效，请重新点击 Discord 登录并勾选社区成员信息权限。",
                )

            # 429 or 5xx
            saw_transient = True
            last_rejection = GuildAuthResult(
                allowed=False,
                reason_code="discord_api_error",
                reason=f"无法读取 Discord 社区成员状态（HTTP {resp.status_code}），请稍后重试。",
                transient_error=True,
            )

        if saw_transient:
            return GuildAuthResult(False, reason_code="discord_api_error",
                                   reason="Discord 暂时无法完成成员核验。", transient_error=True)
        if last_rejection is not None:
            return last_rejection
        return GuildAuthResult(
            allowed=False,
            reason_code="not_in_guild",
            reason=f"你的 Discord 账号尚未加入「{gname}」，加入并完成验证后再重新登录即可进入。",
        )


async def _try_legacy_guilds_list(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    allowed_guild_ids: list[str],
    gname: str,
) -> GuildAuthResult | None:
    try:
        g_resp = await client.get(f"{get_discord_api_base()}/users/@me/guilds", headers=headers, timeout=10.0)
    except Exception:
        return None
    if g_resp.status_code != 200:
        return None
    try:
        guilds = g_resp.json()
    except ValueError:
        return None
    if not isinstance(guilds, list):
        return None
    user_guild_ids = {str(g.get("id") or "").strip() for g in guilds if isinstance(g, dict)}
    for gid in allowed_guild_ids:
        if gid in user_guild_ids:
            return GuildAuthResult(allowed=True, guild_id=gid, tier_id="default")
    return GuildAuthResult(False, reason_code="not_in_guild", reason=f"你的 Discord 账号尚未加入「{gname}」。")


# Keep backward-compatible alias
OAuthGuildMemberProvider = OAuthGuildMemberReadProvider


class BotRoleTierProvider:
    """Optional Bot-token provider when admin explicitly sets `discord_auth_mode=bot_role`."""

    def __init__(self, bot_token: str) -> None:
        self._bot_token = bot_token.strip()

    async def verify_membership(
        self,
        *,
        client: httpx.AsyncClient,
        access_token: str,
        discord_id: str,
        allowed_guild_ids: list[str],
        store: ZyStore,
    ) -> GuildAuthResult:
        if not self._bot_token or not allowed_guild_ids:
            return await OAuthGuildMemberReadProvider().verify_membership(
                client=client,
                access_token=access_token,
                discord_id=discord_id,
                allowed_guild_ids=allowed_guild_ids,
                store=store,
            )
        gname = store.get_setting("discord_guild_name", "类脑服务器") or "类脑服务器"
        last_rejection: GuildAuthResult | None = None
        for gid in allowed_guild_ids:
            try:
                resp = await client.get(
                    f"{get_discord_api_base()}/guilds/{gid}/members/{discord_id}",
                    headers={"Authorization": f"Bot {self._bot_token}"},
                    timeout=15.0,
                )
            except Exception as exc:
                return GuildAuthResult(
                    allowed=False,
                    reason_code="discord_api_error",
                    reason=f"Bot 查询群成员超时（{str(exc)[:80]}）",
                    transient_error=True,
                )
            if resp.status_code == 200:
                try:
                    member = resp.json()
                except ValueError:
                    member = None
                if not isinstance(member, dict) or not isinstance(member.get("roles"), list):
                    return GuildAuthResult(False, reason_code="discord_api_error",
                                           reason="Discord 成员信息缺失，请稍后重试。", transient_error=True)
                eval_res = _evaluate_member_object(
                    member,
                    guild_id=gid,
                    store=store,
                    discord_id=discord_id,
                )
                if eval_res.allowed:
                    return eval_res
                last_rejection = eval_res
            elif resp.status_code not in (404,):
                return GuildAuthResult(
                    allowed=False,
                    reason_code="discord_api_error",
                    reason=f"Bot 查询群成员失败（HTTP {resp.status_code}）",
                    transient_error=True,
                )
        if last_rejection is not None:
            return last_rejection
        return GuildAuthResult(
            allowed=False,
            reason_code="not_in_guild",
            reason=f"未在「{gname}」成员列表中找到你的 Discord 账号。",
        )


def get_guild_auth_provider(store: ZyStore) -> GuildAuthProvider:
    mode = (store.get_setting("discord_auth_mode", "oauth_guild") or "oauth_guild").strip().lower()
    bot_token = (store.get_setting("discord_bot_token", "") or "").strip()
    if mode == "bot_role" and bot_token:
        return BotRoleTierProvider(bot_token)
    return OAuthGuildMemberReadProvider()


# ------------------------------------------------------------------ Single-Use OAuth State & Signed Session Cookie


def _portal_secret() -> bytes:
    return get_portal_secret()


def _sign_payload(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_portal_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_signed(token: str) -> dict[str, Any] | None:
    if not token or len(token) > 4096 or not token.isascii() or "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected = hmac.new(_portal_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
        if not isinstance(data, dict):
            return None
        expiry = float(data.get("exp") or 0)
        if not math.isfinite(expiry) or expiry <= time.time():
            return None
        return data
    except Exception:
        return None


_OAUTH_NONCES: dict[str, tuple[float, str]] = {}
_OAUTH_NONCE_LOCK = threading.Lock()
_MAX_OAUTH_NONCES = 4096
# Keep the latest login after its nonce is consumed: older requests may still be awaiting Discord.
_OAUTH_CTX_SEQUENCES: OrderedDict[str, int] = OrderedDict()


def latest_oauth_sequence(ctx_hash: str) -> int:
    with _OAUTH_NONCE_LOCK:
        return _OAUTH_CTX_SEQUENCES.get(ctx_hash, 0)


ADMIN_TABS = ("accounts", "keys", "quotas", "settings", "mihomo", "monitor", "logs", "audit", "admin-security")
PORTAL_PAGES = ("lottery", "arena", "ticket", "records", "profile")
BRIDGE_TARGETS = {
    "portal_to_admin": ("target_tab", ADMIN_TABS),
    "admin_to_portal": ("target_page", PORTAL_PAGES),
}


def issue_portal_bridge_ticket(discord_id: str, *, direction: str, lease: dict, target: str) -> str:
    field, allowed = BRIDGE_TARGETS[direction]
    if target not in allowed or not discord_id or not lease["browser_bind_hash"]:
        raise ValueError("invalid bridge")
    return _sign_payload({
        "typ": "portal_bridge", "direction": direction, field: target,
        "did": str(discord_id), "lease_id": lease["lease_id"], "admin_ver": lease["admin_ver"],
        "write_epoch": lease["write_epoch"], "browser_bind_hash": lease["browser_bind_hash"],
        "nonce": secrets.token_urlsafe(24), "exp": time.time() + 30,
    })


def verify_portal_bridge_ticket(ticket: str, direction: str) -> dict:
    data = _verify_signed(ticket)
    field, allowed = BRIDGE_TARGETS[direction]
    if (data and data.get("typ") == "portal_bridge" and data.get("direction") == direction
            and data.get(field) in allowed and type(data.get("admin_ver")) is int
            and type(data.get("write_epoch")) is int
            and all(data.get(k) for k in ("did", "nonce", "lease_id", "browser_bind_hash"))):
        return data
    return {}


def sanitize_return_to(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val or not val.startswith("/") or val.startswith("//") or "\\" in val:
        return "/portal"
    if val.startswith("/auth/"):
        return "/portal"
    return val[:200]


def is_oauth_prefetch(headers) -> bool:
    return any("prefetch" in headers.get(key, "").lower() for key in ("purpose", "sec-purpose", "x-purpose"))


def issue_oauth_state(return_to: str = "/portal", ttl_seconds: float = 600.0, *, ctx_hash: str = "") -> str:
    """Issue a signed, server-tracked single-use OAuth2 state token (anti-CSRF & anti-replay)."""
    nonce = secrets.token_urlsafe(18)
    safe_ret = sanitize_return_to(return_to)
    with _OAUTH_NONCE_LOCK:
        now = time.time()
        exp = now + min(max(0.0, float(ttl_seconds)), 600.0)
        # Use a time-based floor across restarts and break ties under the same clock tick.
        seq = int(now * 1_000_000)
        if ctx_hash:
            seq = max(seq, _OAUTH_CTX_SEQUENCES.get(ctx_hash, 0) + 1)
            _OAUTH_CTX_SEQUENCES[ctx_hash] = seq
            _OAUTH_CTX_SEQUENCES.move_to_end(ctx_hash)
            if len(_OAUTH_CTX_SEQUENCES) > _MAX_OAUTH_NONCES:
                _OAUTH_CTX_SEQUENCES.popitem(last=False)
        if len(_OAUTH_NONCES) >= _MAX_OAUTH_NONCES:
            expired_keys = [k for k, (e, _) in _OAUTH_NONCES.items() if e < now]
            for k in expired_keys:
                _OAUTH_NONCES.pop(k, None)
            if len(_OAUTH_NONCES) >= _MAX_OAUTH_NONCES:
                oldest = min(_OAUTH_NONCES.items(), key=lambda kv: kv[1][0])[0]
                _OAUTH_NONCES.pop(oldest, None)
        _OAUTH_NONCES[nonce] = (exp, safe_ret)
    payload: dict[str, Any] = {"n": nonce, "rt": safe_ret, "exp": exp, "iat": now, "seq": seq}
    if ctx_hash:
        payload["ctx"] = ctx_hash
    return _sign_payload(payload)


def peek_oauth_state_ctx(state: str) -> str:
    """Return the signed browser-context hash embedded in state without burning the nonce."""
    data = _verify_signed(state)
    if not data:
        return ""
    val = data.get("ctx")
    return val if isinstance(val, str) and val.isascii() else ""


def consume_oauth_state_with_meta(state: str, *, store: ZyStore | None = None) -> tuple[bool, str, float, int]:
    """Validate and atomically burn an OAuth2 state nonce across single or shared-secret active-active nodes."""
    invalid = (False, "/portal", 0.0, 0)
    data = _verify_signed(state)
    if not data or "typ" in data:
        return invalid
    nonce = str(data.get("n") or "").strip()
    if not nonce:
        return invalid
    exp = float(data.get("exp") or 0)
    now = time.time()
    if exp <= now:
        return invalid
    safe_ret = sanitize_return_to(str(data.get("rt") or "/portal"))
    if not (store or get_store()).consume_once_nonce(scope="portal_oauth", nonce=nonce, exp=exp):
        return invalid
    with _OAUTH_NONCE_LOCK:
        _OAUTH_NONCES.pop(nonce, None)
    return True, safe_ret, float(data.get("iat", 0)), int(data.get("seq", 0))


def consume_oauth_state(state: str, *, store: ZyStore | None = None) -> tuple[bool, str]:
    ok, return_to, _, _ = consume_oauth_state_with_meta(state, store=store)
    return ok, return_to


def verify_oauth_state(state: str) -> bool:
    ok, _ = consume_oauth_state(state)
    return ok


def issue_portal_session(discord_id: str, *, session_ver: int = 1, ttl_seconds: int = 86400 * 7) -> str:
    now = time.time()
    return _sign_payload(
        {
            "did": str(discord_id),
            "sv": int(session_ver),
            "iat": now,
            "exp": now + float(ttl_seconds),
        }
    )


def parse_portal_session_iat(cookie_val: str | None) -> float:
    data = _verify_signed(cookie_val or "")
    if not data or "typ" in data or not str(data.get("did") or "").strip():
        return 0.0
    iat = data.get("iat")
    return float(iat) if isinstance(iat, (int, float)) and math.isfinite(iat) and iat > 0 else 0.0


def parse_portal_session_full(cookie_val: str | None) -> tuple[str | None, int | None]:
    data = _verify_signed(cookie_val or "")
    if not data or "typ" in data:
        return None, None
    did = str(data.get("did") or "").strip()
    if not did:
        return None, None
    sv = int(data["sv"]) if "sv" in data and data["sv"] is not None else None
    return did, sv


def parse_portal_session(cookie_val: str | None) -> str | None:
    did, _ = parse_portal_session_full(cookie_val)
    return did


def build_discord_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
) -> str:
    params = {
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri.strip(),
        "response_type": "code",
        "scope": DISCORD_OAUTH_SCOPE,
        "state": state,
    }
    return f"{get_discord_authorize_url()}?{urlencode(params)}"


def build_discord_avatar_url(discord_id: str, avatar: str | None) -> str:
    av = (avatar or "").strip()
    did = (discord_id or "").strip()
    if not did or not _AVATAR.fullmatch(av):
        return ""
    cdn_base = os.environ.get("DISCORD_CDN_BASE", "https://cdn.discordapp.com").rstrip("/")
    ext = "gif" if av.startswith("a_") else "png"
    return f"{cdn_base}/avatars/{did}/{av}.{ext}?size=128"


async def cache_discord_avatar(client: httpx.AsyncClient | None, discord_id: str, avatar: str) -> bool:
    """Warm the proxy cache without making login depend on CDN availability."""
    if client is None:
        return False
    avatar = (avatar or "").strip()
    url = build_discord_avatar_url(discord_id, avatar)
    if not url:
        return False
    try:
        from .db import get_data_dir

        path = get_data_dir() / "avatar_cache" / avatar
        try:
            if time.time() - path.stat().st_mtime < _AVATAR_TTL:
                return True
        except OSError:
            pass
        return await _fetch_avatar(client, url, path) is not None
    except Exception:
        return False


# ------------------------------------------------------------------ OAuth Code Exchange & Token Persistence


async def complete_discord_oauth_detailed(
    *,
    client: httpx.AsyncClient,
    store: ZyStore,
    code: str,
    redirect_uri: str,
) -> OAuthOutcome:
    """Exchange OAuth code -> verify target Discord server & roles -> persist encrypted tokens & activate lease."""
    client_id = store.get_setting("discord_client_id", "").strip()
    client_secret = store.get_setting("discord_client_secret", "").strip()
    if not client_id or not client_secret:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_not_configured",
            message="管理员尚未配置 Discord OAuth2 Client ID / Secret。",
        )

    try:
        tok_resp = await client.post(
            f"{get_discord_api_base()}/oauth2/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=15.0,
        )
    except Exception as exc:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_token_exchange_failed",
            message=f"连接 Discord 换取令牌超时（{str(exc)[:80]}），请重新登录。",
        )
    if tok_resp.status_code != 200:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_token_exchange_failed",
            message=f"Discord 授权码换取令牌失败（HTTP {tok_resp.status_code}），请重新登录。",
        )
    tok_json = tok_resp.json()
    access_token = str(tok_json.get("access_token") or "").strip()
    refresh_token = str(tok_json.get("refresh_token") or "").strip()
    expires_in = int(tok_json.get("expires_in") or 604800)
    if not access_token:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_token_exchange_failed",
            message="Discord 未返回有效的 access_token。",
        )

    try:
        me_resp = await client.get(
            f"{get_discord_api_base()}/users/@me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15.0,
        )
    except Exception as exc:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_api_error",
            message=f"读取 Discord 用户信息超时（{str(exc)[:80]}）。",
        )
    if me_resp.status_code != 200:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_api_error",
            message=f"读取 Discord 用户信息失败（HTTP {me_resp.status_code}）。",
        )
    me = me_resp.json()
    discord_id = str(me.get("id") or "").strip()
    username = str(me.get("username") or "").strip()
    global_name = str(me.get("global_name") or username).strip()
    avatar = str(me.get("avatar") or "").strip()
    if not discord_id:
        return OAuthOutcome(
            ok=False,
            reason_code="discord_api_error",
            message="无法识别 Discord 用户 ID。",
        )

    if not store.is_admin_discord(discord_id) and store.check_and_lock_pre_blacklist(
            discord_id, username, authoritative_username=True):
        return OAuthOutcome(False, PreBlacklistError.reason_code, PreBlacklistError.message)

    if avatar and _AVATAR.fullmatch(avatar):
        try:
            await cache_discord_avatar(client, discord_id, avatar)
        except Exception:
            pass

    standing = store.get_standing(discord_id)
    if standing.get("permanent_banned") or standing.get("ban_count", 0) >= 3:
        return OAuthOutcome(False, "permanent_banned", str(PermanentBanError()))
    if store.is_maintenance_closed() and not store.is_admin_discord(discord_id):
        return OAuthOutcome(False, "site_maintenance", store.get_maintenance_message())
    existing_u = store.get_discord_user(discord_id)
    if existing_u and existing_u["is_banned"]:
        info = store.ban_info(existing_u)
        if time.time() < info["ban_expires_at"] or info["active_appeal"]:
            # Authenticate for the appeal-only portal without renewing the lease or issuing a key.
            return OAuthOutcome(True, "account_banned", "账号封禁中，可查看或提交申诉。", user=existing_u)
        store.tick_lottery_and_audits()
        if store.get_standing(discord_id).get("permanent_banned"):
            return OAuthOutcome(False, "permanent_banned", str(PermanentBanError()))
        return OAuthOutcome(False, "account_banned", "封禁申诉期已结束，请重新登录。")

    allowed_guilds = parse_allowed_guild_ids(
        store.get_setting("discord_allowed_guild_ids", "")
    )
    provider = get_guild_auth_provider(store)
    auth_res = await provider.verify_membership(
        client=client,
        access_token=access_token,
        discord_id=discord_id,
        allowed_guild_ids=allowed_guilds,
        store=store,
    )
    if not auth_res.allowed:
        return OAuthOutcome(
            ok=False,
            reason_code=auth_res.reason_code or "discord_access_required",
            message=auth_res.reason or "未通过社区服务器成员与身份组核验。",
        )

    try:
        user, key_row = store.issue_or_get_discord_key(
            discord_id=discord_id,
            username=username,
            global_name=global_name,
            avatar=avatar,
            guild_id=auth_res.guild_id,
            roles=auth_res.roles,
            resolved_tier_id=auth_res.tier_id,
            access_token=access_token,
            refresh_token=refresh_token,
            token_expires_at=time.time() + max(60, expires_in),
            activate_lease=True,
        )
    except PreBlacklistError as exc:
        # The target may have been added while awaiting membership verification.
        store.check_and_lock_pre_blacklist(discord_id, username, authoritative_username=True)
        return OAuthOutcome(False, exc.reason_code, str(exc))
    except PermanentBanError as exc:
        return OAuthOutcome(False, exc.reason_code, str(exc))
    except ValueError as exc:
        if str(exc) != "account_banned":
            raise
        return OAuthOutcome(False, "account_banned", "账号已被封禁。")
    if user.get("is_banned"):
        reason = f"（{user['ban_reason']}）" if user.get("ban_reason") else ""
        return OAuthOutcome(
            ok=False,
            reason_code="account_banned",
            message=f"你的账号已被管理员限制使用公益站{reason}。",
            user=user,
        )
    return OAuthOutcome(ok=True, reason_code="ok", message="ok", user=user, key_row=key_row)


async def complete_discord_oauth(
    *,
    client: httpx.AsyncClient,
    store: ZyStore,
    code: str,
    redirect_uri: str,
) -> tuple[bool, str, dict[str, Any] | None, dict[str, Any] | None]:
    """Backward-compatible tuple wrapper around `complete_discord_oauth_detailed`."""
    res = await complete_discord_oauth_detailed(
        client=client,
        store=store,
        code=code,
        redirect_uri=redirect_uri,
    )
    return res.ok, res.message, res.user, res.key_row


# ------------------------------------------------------------------ Encrypted Refresh-Token Silent Re-Verification

_USER_REVERIFY_LOCKS: dict[str, tuple[int, asyncio.Lock]] = {}
_REVERIFY_MAP_LOCK = threading.Lock()
_INFLIGHT_BG_TASKS: set[asyncio.Task[Any]] = set()


def _get_user_async_lock(discord_id: str) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    with _REVERIFY_MAP_LOCK:
        cur = _USER_REVERIFY_LOCKS.get(discord_id)
        if cur is not None and cur[0] == loop_id:
            return cur[1]
        lk = asyncio.Lock()
        _USER_REVERIFY_LOCKS[discord_id] = (loop_id, lk)
        return lk


async def _refresh_discord_access_token(
    *,
    client: httpx.AsyncClient,
    store: ZyStore,
    discord_id: str,
    refresh_token: str,
) -> tuple[str | None, str, bool]:
    """Use OAuth refresh_token to rotate access_token + refresh_token.

    Returns (new_access_token, error_message, is_permanent_revocation).
    """
    client_id = store.get_setting("discord_client_id", "").strip()
    client_secret = store.get_setting("discord_client_secret", "").strip()
    if not client_id or not client_secret:
        return None, "Discord OAuth2 未配置", False
    try:
        resp = await client.post(
            f"{get_discord_api_base()}/oauth2/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=15.0,
        )
    except Exception as exc:
        return None, f"刷新 Discord 令牌超时: {str(exc)[:80]}", False

    if resp.status_code == 200:
        data = resp.json() if resp.content else {}
        new_acc = str(data.get("access_token") or "").strip()
        new_ref = str(data.get("refresh_token") or refresh_token).strip()
        exp_in = int(data.get("expires_in") or 604800)
        if new_acc:
            store.save_discord_oauth_tokens(
                discord_id,
                access_token=new_acc,
                refresh_token=new_ref,
                token_expires_at=time.time() + max(60, exp_in),
            )
            return new_acc, "", False
        return None, "Discord 刷新响应缺少 access_token", False

    if resp.status_code in (400, 401):
        # Invalid client credentials are not evidence that a member revoked consent.
        try:
            error = resp.json()
        except ValueError:
            error = None
        if isinstance(error, dict) and error.get("error") == "invalid_grant":
            return None, "你的 Discord 授权已过期或已在 Discord 设置中解除授权，请回门户重新点击登录。", True

    return None, f"刷新 Discord 令牌失败（HTTP {resp.status_code}）", False


async def reverify_discord_user(
    *,
    client: httpx.AsyncClient,
    store: ZyStore,
    discord_id: str,
    force: bool = False,
    expected_gate_ver: int | None = None,
    expected_session_ver: int | None = None,
    expected_activated_at: float | None = None,
) -> ReverifyOutcome:
    """Silently re-verify a Discord user's guild membership & roles using their encrypted OAuth token.

    - Serialized per `discord_id` via `asyncio.Lock` so rotating `refresh_token` never races.
    - Deletes the live user and key if they left the server, lost required roles,
      got muted/blocked, or revoked OAuth consent in Discord.
    - Fails open on transient Discord network/5xx/429 outages so legitimate users are never falsely kicked.
    """
    did = str(discord_id or "").strip()
    if not did:
        return ReverifyOutcome(ok=False, active=False, reason_code="invalid_user", message="无效的 Discord ID")

    lock = _get_user_async_lock(did)
    async with lock:
        user = store.get_discord_user(did)
        if user is None:
            return ReverifyOutcome(ok=False, active=False, reason_code="user_not_found", message="用户不存在")
        if user.get("is_banned"):
            return ReverifyOutcome(
                ok=True,
                active=False,
                reason_code="account_banned",
                message=user.get("ban_reason") or "账号已被封禁",
                user=user,
            )

        now = time.time()
        if store.is_admin_discord(did):
            return ReverifyOutcome(ok=True, active=True, skipped=True, user=user)
        enforcing = expected_gate_ver is not None
        gate_ver = store.role_gate()["version"]
        if ((enforcing and (gate_ver != expected_gate_ver or now >= user["activated_until"]))
                or (expected_session_ver is not None and expected_session_ver != user["session_ver"])
                or (expected_activated_at is not None and expected_activated_at != user["activated_at"])):
            return ReverifyOutcome(False, True, reason_code="stale_snapshot", skipped=True)

        snapshot = dict(expected_gate_ver=gate_ver, expected_session_ver=user["session_ver"],
                        expected_activated_at=user["activated_at"])

        def revoke(reason, message):
            if not store.kick_delete(did, reason="guild_revoked", **snapshot):
                return ReverifyOutcome(False, True, reason_code="stale_snapshot", skipped=True)
            return ReverifyOutcome(True, False, reason_code=reason, message=message)

        if now >= user["activated_until"]:
            store.kick_delete(did, reason="lease_expired", now=now, session_ver=user["session_ver"])
            return ReverifyOutcome(ok=True, active=False, reason_code="lease_expired", message="租约已过期。")
        try:
            reverify_hours = float(store.get_setting("discord_reverify_hours", "24") or "24")
        except ValueError:
            reverify_hours = 24.0

        if not force:
            if reverify_hours <= 0:
                return ReverifyOutcome(ok=True, active=(user.get("guild_status") == "active"), skipped=True, user=user)
            if float(user.get("reverify_backoff_until") or 0.0) > now:
                return ReverifyOutcome(ok=True, active=(user.get("guild_status") == "active"), skipped=True, user=user)
            if (now - float(user.get("guild_verified_at") or 0.0)) < (reverify_hours * 3600.0):
                return ReverifyOutcome(ok=True, active=(user.get("guild_status") == "active"), skipped=True, user=user)

        allowed_guilds = parse_allowed_guild_ids(store.get_setting("discord_allowed_guild_ids", ""))
        if enforcing and not allowed_guilds:
            return ReverifyOutcome(False, True, reason_code="discord_api_error", transient_error=True)
        mode = (store.get_setting("discord_auth_mode", "oauth_guild") or "oauth_guild").strip().lower()
        bot_token = (store.get_setting("discord_bot_token", "") or "").strip()

        tokens = store.get_discord_oauth_tokens(did)
        access_token = tokens.get("access_token") or ""
        refresh_token = tokens.get("refresh_token") or ""
        token_exp = float(tokens.get("token_expires_at") or 0.0)

        # If not using bot_role mode, we need a valid user OAuth token
        if not (mode == "bot_role" and bot_token):
            if not refresh_token and (not access_token or 0 < token_exp <= now):
                if force:
                    return ReverifyOutcome(
                        ok=False,
                        active=(user.get("guild_status") == "active"),
                        reason_code="no_oauth_token",
                        message="该用户尚未保存 OAuth 刷新令牌（旧版登录记录），下次用户登录门户后将自动采集。",
                        user=user,
                    )
                return ReverifyOutcome(ok=True, active=(user.get("guild_status") == "active"), skipped=True, user=user)

            if (not access_token or token_exp <= now + 120.0) and refresh_token:
                new_acc, err_msg, is_perm = await _refresh_discord_access_token(
                    client=client,
                    store=store,
                    discord_id=did,
                    refresh_token=refresh_token,
                )
                if new_acc:
                    access_token = new_acc
                elif is_perm:
                    return revoke("oauth_revoked", err_msg)
                else:
                    store.bump_discord_reverify_backoff(did, now + TRANSIENT_REVERIFY_BACKOFF_SECONDS)
                    return ReverifyOutcome(
                        ok=False,
                        active=(user.get("guild_status") == "active"),
                        reason_code="discord_api_error",
                        message=err_msg,
                        transient_error=True,
                        user=user,
                    )

        provider = get_guild_auth_provider(store)
        auth_res = await provider.verify_membership(
            client=client,
            access_token=access_token,
            discord_id=did,
            allowed_guild_ids=allowed_guilds,
            store=store,
        )

        # If access_token got 401 before token_exp AND we still have a refresh_token, try refreshing once!
        if (
            not auth_res.allowed
            and auth_res.reason_code == "oauth_revoked"
            and refresh_token
            and not (mode == "bot_role" and bot_token)
        ):
            new_acc, err_msg, is_perm = await _refresh_discord_access_token(
                client=client,
                store=store,
                discord_id=did,
                refresh_token=refresh_token,
            )
            if new_acc:
                auth_res = await provider.verify_membership(
                    client=client,
                    access_token=new_acc,
                    discord_id=did,
                    allowed_guild_ids=allowed_guilds,
                    store=store,
                )
            elif is_perm:
                return revoke("oauth_revoked", err_msg)
            else:
                store.bump_discord_reverify_backoff(did, now + TRANSIENT_REVERIFY_BACKOFF_SECONDS)
                return ReverifyOutcome(
                    ok=False,
                    active=(user.get("guild_status") == "active"),
                    reason_code="discord_api_error",
                    message=err_msg,
                    transient_error=True,
                    user=user,
                )

        if auth_res.allowed:
            if not enforcing and user.get("avatar") and _AVATAR.fullmatch(user["avatar"]):
                try:
                    await cache_discord_avatar(client, did, user["avatar"])
                except Exception:
                    pass
            updated = store.record_discord_reverify_success(
                did,
                guild_id=auth_res.guild_id or user.get("guild_id", ""),
                roles=auth_res.roles,
                resolved_tier_id=auth_res.tier_id,
                **snapshot,
            )
            if updated is None:
                return ReverifyOutcome(False, True, reason_code="stale_snapshot", skipped=True)
            return ReverifyOutcome(
                ok=True,
                active=True,
                reason_code="ok",
                message="社区身份与身份组核验通过",
                user=updated,
            )

        if auth_res.transient_error or auth_res.reason_code not in EVICTION_REASONS:
            store.bump_discord_reverify_backoff(did, now + TRANSIENT_REVERIFY_BACKOFF_SECONDS)
            return ReverifyOutcome(
                ok=False,
                active=(user.get("guild_status") == "active"),
                reason_code=auth_res.reason_code or "discord_api_error",
                message=auth_res.reason,
                transient_error=True,
                user=user,
            )

        return revoke(auth_res.reason_code, auth_res.reason or "未通过社区服务器成员复核")


def maybe_schedule_background_reverify(
    *,
    client: httpx.AsyncClient | None,
    store: ZyStore,
    discord_id: str | None,
) -> None:
    """Schedule a non-blocking background guild/role check if the user's verification TTL has elapsed."""
    if client is None or not discord_id:
        return
    did = str(discord_id).strip()
    if not did:
        return
    user = store.get_discord_user(did)
    if not user or user.get("is_banned") or user.get("guild_status") != "active" or store.is_admin_discord(did):
        return
    try:
        reverify_hours = float(store.get_setting("discord_reverify_hours", "24") or "24")
    except ValueError:
        reverify_hours = 24.0
    if reverify_hours <= 0:
        return
    now = time.time()
    if float(user.get("reverify_backoff_until") or 0.0) > now:
        return
    if (now - float(user.get("guild_verified_at") or 0.0)) < (reverify_hours * 3600.0):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(
        reverify_discord_user(client=client, store=store, discord_id=did, force=False)
    )
    _INFLIGHT_BG_TASKS.add(task)
    task.add_done_callback(_INFLIGHT_BG_TASKS.discard)
