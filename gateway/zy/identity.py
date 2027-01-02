"""Public member identity. Internal peer sync never uses these serializers."""
import asyncio
import hmac
import json
import os
import re
import tempfile
import time
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import Response
from fastapi.routing import APIRoute

_ID = re.compile(r"(?<!\d)\d{17,20}(?!\d)")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HASH_KEYS = frozenset({"seed_hash", "server_seed"})
_AVATAR = re.compile(r"(?:a_)?[0-9a-f]{32}")
_AVATAR_TYPES = {"image/png", "image/webp", "image/gif", "image/jpeg"}
_AVATAR_LIMIT = 2 * 1024 * 1024
_AVATAR_TTL = 7 * 86400
_ADMIN_CONFIG_KEYS = frozenset({
    "role_id", "discord_role_id", "guild_id", "discord_guild_id",
    "discord_allowed_guild_ids", "discord_required_role_ids",
    "discord_blocked_role_ids", "discord_primary_roles_json",
    "discord_client_id",
})


def member_token(did: str) -> str:
    return "m_" + hmac.digest(b"yunma-kitchen/member/v2.3", str(did).encode(), "sha256").hex()[:12]


def identity(row, admin=True):
    row = dict(row)
    did = str(row.get("discord_id") or "").strip()

    def name(key):
        value = (row.get(key) or "").strip()
        return "" if value == did or _ID.search(value) else value

    username, nickname = name("username"), name("global_name")
    key_name = name("key_name")
    avatar = (row.get("avatar") or "").strip()
    has_avatar = bool(_AVATAR.fullmatch(avatar))

    if not admin:
        return dict(
            display_name=nickname or username or "社区成员",
            avatar_url=f"/api/portal/avatar/{avatar}" if has_avatar else "",
        )

    disp = nickname or username or (key_name or "未命名成员")
    handle = f"@{username}" if username else ""
    ref = f"@{username}" if username else member_token(did)
    return dict(
        display_name=disp,
        username=username,
        handle=handle,
        sub_label=handle,
        member_ref=ref,
        avatar_url=f"/__zy/admin/avatar/{avatar}" if has_avatar else "",
    )


def resolve(store, target):
    target = str(target or "").strip()
    if not target:
        raise ValueError("目标成员不能为空")
    if target.isdigit():
        return target
    with closing(store._connect()) as conn:
        if target.startswith("m_") and len(target) == 14:
            for did, in conn.execute("SELECT discord_id FROM discord_users UNION SELECT discord_id FROM user_standing_ledger"):
                if member_token(did) == target.casefold():
                    return str(did)
            raise ValueError("未找到成员")
        uname = target.lstrip("@").casefold()
        rows = conn.execute(
            "SELECT discord_id FROM discord_users WHERE lower(username)=? UNION ALL SELECT discord_id FROM user_standing_ledger WHERE lower(username)=?",
            (uname, uname),
        ).fetchall()
        hits = list(dict.fromkeys(str(r[0]) for r in rows))
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise ValueError(f"匹配多个成员（同名冲突 @{target.lstrip('@')}），请指定 member_ref 或 18 位数字 ID")
        row = conn.execute("SELECT 1 FROM discord_users WHERE discord_id=?", (target,)).fetchone()
        if row:
            return target
        raise ValueError("未找到成员")


def matches(row, q):
    q = q.strip().casefold()
    if not q:
        return True
    did = str(row.get("discord_id") or "").casefold()
    uname = str(row.get("username") or "").casefold()
    gname = str(row.get("global_name") or "").casefold()
    dname = str(row.get("display_name") or "").casefold()
    ref = str(row.get("member_ref") or "").casefold()
    sub = str(row.get("sub_label") or "").casefold()
    kname = str(row.get("key_name") or "").casefold()
    kid = str(row.get("key_id") or "").casefold()
    return (q == did or q == uname or q == f"@{uname}" or q in uname or
            q in gname or q in dname or q in sub or q == ref or q in kname or q in kid)


def browser_data(value, admin, key=""):
    if admin and key in _ADMIN_CONFIG_KEYS:
        return value
    if isinstance(value, list):
        return [browser_data(v, admin, key) for v in value]
    if isinstance(value, dict):
        if value.get("discord_id"):
            value.update(identity(value, admin))
            if _ID.fullmatch(str(value.get("discord_id", ""))):
                value.pop("discord_id", None)
            elif not admin:
                value.pop("discord_id", None)
            if not admin:
                for k in ("avatar", "username", "handle", "sub_label", "member_ref"):
                    value.pop(k, None)
            value.pop("public_code", None)
        return {k: browser_data(v, admin, k) for k, v in value.items()}
    if isinstance(value, str):
        if key in _HASH_KEYS and _HEX64.fullmatch(value):
            return value
        if _ID.search(value):
            if not admin:
                return _ID.sub("***", value)
            return _ID.sub(lambda m: member_token(m[0]), value)
    return value


class BrowserRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def sanitized(request):
            response = await handler(request)
            if (response.headers.get("content-type", "").startswith("application/json")
                    and getattr(response, "body", None)):
                data = browser_data(json.loads(response.body), self.path.startswith("/__zy/admin"))
                response.body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                response.headers["content-length"] = str(len(response.body))
            return response
        return sanitized


async def _fetch_avatar(client: httpx.AsyncClient, url: str, path: Path) -> tuple[str, bytes] | None:
    """Validate and atomically publish the same cache format for OAuth and proxy reads."""
    async with asyncio.timeout(3.0):
        resp = await client.get(url, timeout=3.0, follow_redirects=False)
    mime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if resp.status_code != 200 or mime not in _AVATAR_TYPES or not 0 < len(resp.content) <= _AVATAR_LIMIT:
        return None

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(mime.encode() + b"\n" + resp.content)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return mime, resp.content


async def avatar_response(store, client, token):
    from .db import get_data_dir
    if not _AVATAR.fullmatch(token):
        return Response(status_code=404)
    path = get_data_dir() / "avatar_cache" / token
    headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
    allowed = {"image/png", "image/webp", "image/gif", "image/jpeg"}
    try:
        if time.time() - path.stat().st_mtime < 604800:
            mime, data = path.read_bytes().split(b"\n", 1)
            if mime.decode() in allowed:
                return Response(data, media_type=mime.decode(), headers=headers)
    except (OSError, ValueError):
        pass
    url = store.arena_avatar_url(token)
    if client and url:
        try:
            async with asyncio.timeout(3.0):
                image = await client.get(url, timeout=3.0, follow_redirects=False)
            mime = image.headers.get("content-type", "").split(";")[0]
            if image.status_code == 200 and mime in allowed and 0 < len(image.content) <= 2097152:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                    tmp.write(mime.encode() + b"\n" + image.content)
                try:
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
                return Response(image.content, media_type=mime, headers=headers)
        except (httpx.HTTPError, OSError, TimeoutError):
            pass
    return Response(status_code=404)
