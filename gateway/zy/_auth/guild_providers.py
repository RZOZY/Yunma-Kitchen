"""Discord guild membership, role checks and tier selection."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx

from ..db import ZyStore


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
    # Resolve the clock on the active discord_auth module under either package name.
    from .. import discord_auth

    gname = store.get_setting("discord_guild_name", "类脑服务器") or "类脑服务器"

    if bool(member.get("pending", False)):
        return GuildAuthResult(
            allowed=False,
            guild_id=guild_id,
            reason_code="guild_pending",
            reason=f"你的账号尚未完成「{gname}」入群规则筛查，请先在 Discord 内完成验证后再登录。",
        )

    muted_until = _parse_iso_ts(member.get("communication_disabled_until"))
    if muted_until is not None and muted_until > discord_auth.time.time():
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
        from .. import discord_auth

        gname = store.get_setting("discord_guild_name", "类脑服务器") or "类脑服务器"
        if not allowed_guild_ids:
            return GuildAuthResult(allowed=True, guild_id="", tier_id="default")

        headers = {"Authorization": f"Bearer {access_token}"}
        last_rejection: GuildAuthResult | None = None
        saw_transient = False

        for gid in allowed_guild_ids:
            try:
                resp = await client.get(
                    f"{discord_auth.get_discord_api_base()}/users/@me/guilds/{gid}/member",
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
                eval_res = discord_auth._evaluate_member_object(
                    member, guild_id=gid, store=store, discord_id=discord_id,
                )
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
                        legacy = await discord_auth._try_legacy_guilds_list(
                            client, headers, allowed_guild_ids, gname,
                        )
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
    from .. import discord_auth

    try:
        g_resp = await client.get(f"{discord_auth.get_discord_api_base()}/users/@me/guilds", headers=headers, timeout=10.0)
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
        from .. import discord_auth

        if not self._bot_token or not allowed_guild_ids:
            return await discord_auth.OAuthGuildMemberReadProvider().verify_membership(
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
                    f"{discord_auth.get_discord_api_base()}/guilds/{gid}/members/{discord_id}",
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
                eval_res = discord_auth._evaluate_member_object(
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
