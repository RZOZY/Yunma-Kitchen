"""Direct HTTP streaming and non-streaming transport layer.

Provides high-performance, browserless HTTP communication with Google AI Studio
using connection pooling and chunk streaming.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
from collections.abc import AsyncGenerator, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from aistudio_api.config import settings
from aistudio_api.domain.errors import TransportError
from aistudio_api.infrastructure.account.cookie_parser import (
    apply_set_cookies,
    calculate_sapisid_hash,
    compute_session_anchor,
    filter_minimal_cookies,
    get_cookie_id_from_meta,
    get_tier_header_value,
    load_cookies_from_auth_file,
)
from aistudio_api.infrastructure.gateway.headers import (
    merge_header_case_insensitive,
)
from aistudio_api.infrastructure.utils.logger import get_logger

if TYPE_CHECKING:
    from aistudio_api.infrastructure.gateway.client import PreparedRequest

logger = get_logger("transport")

_pending_rpc: ContextVar[PreparedRequest | None] = ContextVar("pending_rpc", default=None)


@contextlib.contextmanager
def track_rpc(request: PreparedRequest) -> Iterator[None]:
    """Carry the attempt through the shared session without mutating its state."""
    token = _pending_rpc.set(request)
    try:
        yield
    finally:
        _pending_rpc.reset(token)


def _mark_dispatched(url: str) -> None:
    request = _pending_rpc.get()
    if request is not None and request.url == url:
        request.rpc_dispatched = True


# 这些头由本层重新计算或由 httpx 自行填充，必须整条剔除后再重建。
_DROPPED_HEADER_NAMES = frozenset(
    {
        "host",
        "accept-encoding",
        "content-length",
        "authorization",
        "x-goog-authuser",
        "x-aistudio-g1-tier",
    }
)


def _get_auth_cookies(auth_file: str | None = None) -> dict[str, str] | None:
    """Read credentials from the bound auth_file or active account."""
    if auth_file:
        cookies = load_cookies_from_auth_file(auth_file)
        if cookies:
            return cookies
    try:
        from aistudio_api.infrastructure.account.account_store import AccountStore

        store = AccountStore()
        active = store.get_active_account()
        if not active:
            return None
        auth_path = store.get_auth_path_optional(active.id, require_exists=True)
        if auth_path:
            cookies = load_cookies_from_auth_file(auth_path)
            if cookies:
                return cookies
    except Exception:
        pass
    return None


def _get_active_account_tier() -> str:
    """Read active account's subscription tier."""
    try:
        from aistudio_api.infrastructure.account.account_store import AccountStore

        store = AccountStore()
        active = store.get_active_account()
        if active and getattr(active, "tier", None):
            return str(active.tier)
    except Exception:
        pass
    return "Free"


_cookie_locks: dict[tuple[int, str], asyncio.Lock] = {}


async def _sync_response_cookies(
    resp: httpx.Response,
    auth_file: str | None = None,
    cookies: dict[str, str] | None = None,
    expected_cookie_id: str | None = None,
) -> None:
    """捕获上游响应中的 Set-Cookie 并同步回内存与 AccountStore。"""
    set_cookies = resp.headers.get_list("set-cookie")
    if not set_cookies:
        return
    key = str(Path(auth_file).resolve()) if auth_file else str(id(cookies))
    loop_key = (id(asyncio.get_running_loop()), key)
    async with _cookie_locks.setdefault(loop_key, asyncio.Lock()):
        target_map = (
            cookies if cookies is not None else (_get_auth_cookies(auth_file) or {})
        )
        updated = apply_set_cookies(target_map, set_cookies)
        if not updated:
            return
        logger.debug("捕获上游 Set-Cookie 更新: %s", updated)
        if not auth_file:
            return
        try:
            from aistudio_api.infrastructure.account.account_store import AccountStore

            AccountStore().update_account_cookies(
                auth_file=auth_file,
                new_cookies={k: target_map[k] for k in updated},
                expected_cookie_id=expected_cookie_id,
            )
        except Exception as e:
            logger.debug("持久化 Set-Cookie 失败: %s", e)


async def _ensure_authorization_header(
    headers: dict[str, str],
    auth_user: str = "0",
    tier: str | None = None,
    auth_file: str | None = None,
    cookies: dict[str, str] | None = None,
) -> dict[str, str]:
    """Ensure SAPISIDHASH Authorization, X-Goog-AuthUser, and X-AIStudio-G1-Tier are set."""
    incoming_auth = ""
    for k, v in headers.items():
        if k.lower() == "authorization" and v:
            incoming_auth = str(v)
            break

    # 大小写不敏感累积：HTTP/2 会把同名头压成同一个名字，若字典里残留仅大小写不同的
    # 两个键（如 -bin 与 -Bin），httpx 会把两条都发出去并触发上游 403。
    clean_headers: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in _DROPPED_HEADER_NAMES:
            continue
        merge_header_case_insensitive(clean_headers, str(k), str(v))
    merge_header_case_insensitive(
        clean_headers, "X-Goog-AuthUser", str(auth_user or "0")
    )
    effective_tier = tier if tier is not None else _get_active_account_tier()
    tier_header = get_tier_header_value(effective_tier)
    if tier_header:
        merge_header_case_insensitive(clean_headers, "X-AIStudio-G1-Tier", tier_header)

    raw_cookie_dict = cookies or _get_auth_cookies(auth_file)
    cookie_dict = filter_minimal_cookies(raw_cookie_dict) if raw_cookie_dict else None

    if cookie_dict:
        fresh_auth = calculate_sapisid_hash(cookie_dict)
        if fresh_auth:
            merge_header_case_insensitive(clean_headers, "Authorization", fresh_auth)
        elif incoming_auth:
            merge_header_case_insensitive(clean_headers, "Authorization", incoming_auth)
        merge_header_case_insensitive(
            clean_headers,
            "Cookie",
            "; ".join(f"{k}={v}" for k, v in cookie_dict.items() if v),
        )
    elif incoming_auth:
        merge_header_case_insensitive(clean_headers, "Authorization", incoming_auth)

    return clean_headers


@dataclass
class _Pool:
    client: httpx.AsyncClient
    in_flight: int = 0
    retired: bool = False


class HTTPStreamTransport:
    """Direct HTTP streaming and non-streaming transport layer."""

    def __init__(self, proxy_url: str | None = None, timeout: float = 900.0) -> None:
        self.proxy_url = proxy_url or settings.proxy_url
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

        self._closing: set[asyncio.Task[None]] = set()
        self._pools: dict[tuple[str, str | int, str | None], _Pool] = {}

    async def close(self) -> None:
        pools = list(self._pools.values())
        self._pools.clear()
        for pool in pools:
            pool.retired = True
        if self._client is not None:
            client, self._client = self._client, None
            await client.aclose()
        for pool in pools:
            if not pool.in_flight:
                await pool.client.aclose()

    async def _acquire(
        self, account: str, revision: str | int, proxy_url: str | None = None,
    ) -> _Pool:
        if self._client is not None and not self._client.is_closed:
            return _Pool(self._client, in_flight=1)
        proxy = self.proxy_url if proxy_url is None else proxy_url
        key = (account, revision, proxy)
        pool = self._pools.get(key)
        if pool is None:
            from aistudio_api.infrastructure.gateway import h2_heartbeat

            with contextlib.suppress(Exception):
                h2_heartbeat.install()
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(None, connect=20.0, read=self.timeout, write=60.0, pool=20.0),
                proxy=proxy or None,
                trust_env=not bool(proxy),
                http2=True,
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
            )
            client.headers.pop("accept-encoding", None)
            for old_key in list(self._pools):
                if old_key[0] == account:
                    old = self._pools.pop(old_key)
                    old.retired = True
                    if not old.in_flight:
                        task = asyncio.create_task(old.client.aclose())
                        self._closing.add(task)
                        task.add_done_callback(self._closing.discard)
            pool = self._pools[key] = _Pool(client)
        pool.in_flight += 1
        return pool

    @staticmethod
    async def _release(pool: _Pool) -> None:
        pool.in_flight -= 1
        if pool.retired and not pool.in_flight:
            await pool.client.aclose()

    async def send_request(
        self,
        *,
        url: str,
        headers: dict[str, str],
        body: str,
        auth_user: str = "0",
        tier: str | None = None,
        auth_file: str | None = None,
        cookies: dict[str, str] | None = None,
        expected_cookie_id: str | None = None,
        account_id: str | None = None,
        revision: str | int | None = None,
    ) -> tuple[int, bytes]:
        """Execute non-streaming HTTP request directly."""
        t0 = time.perf_counter()
        # 必须在网络等待前捕获 Cookie 与代际，不能用响应到达后的新凭据回填。
        request_cookies = (
            cookies if cookies is not None else (_get_auth_cookies(auth_file) or {})
        )
        cookie_id = (
            expected_cookie_id
            if expected_cookie_id is not None
            else get_cookie_id_from_meta(auth_file)
        )
        clean_headers = await _ensure_authorization_header(
            headers,
            auth_user=auth_user,
            tier=tier,
            auth_file=auth_file,
            cookies=request_cookies,
        )
        logger.debug(
            "发送请求: url=%s, body_len=%d, u/%s",
            url,
            len(body),
            auth_user,
        )

        account = account_id or (
            str(Path(auth_file).resolve()) if auth_file else hashlib.sha256(
                (compute_session_anchor(request_cookies) or clean_headers.get("Authorization", "")).encode()
            ).hexdigest() + "/" + auth_user
        )
        pool = await self._acquire(account, revision if revision is not None else cookie_id)
        client = pool.client
        try:
            req = client.build_request(
                "POST", url, headers=clean_headers, content=body.encode("utf-8")
            )
            req.headers.pop("accept-encoding", None)
            _mark_dispatched(url)
            resp = await client.send(req)
            await _sync_response_cookies(
                resp,
                auth_file=auth_file,
                cookies=request_cookies,
                expected_cookie_id=cookie_id,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.debug(
                "请求完成: status=%d, 耗时=%.1fms, 响应长度=%d",
                resp.status_code,
                elapsed_ms,
                len(resp.content),
            )
            return resp.status_code, resp.content
        except Exception as exc:
            err_detail = (
                f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            )
            logger.error("HTTP 请求失败: url=%s, error=%s", url, err_detail)
            raise TransportError(f"HTTP request failed: {err_detail}") from exc
        finally:
            await self._release(pool)

    async def send_streaming_request(
        self,
        *,
        url: str,
        headers: dict[str, str],
        body: str,
        auth_user: str = "0",
        tier: str | None = None,
        auth_file: str | None = None,
        cookies: dict[str, str] | None = None,
        expected_cookie_id: str | None = None,
        account_id: str | None = None,
        revision: str | int | None = None,
    ) -> AsyncGenerator[tuple[str, object], None]:
        """Stream HTTP response chunks directly."""
        # 必须在网络等待前捕获 Cookie 与代际，不能用响应到达后的新凭据回填。
        request_cookies = (
            cookies if cookies is not None else (_get_auth_cookies(auth_file) or {})
        )
        cookie_id = (
            expected_cookie_id
            if expected_cookie_id is not None
            else get_cookie_id_from_meta(auth_file)
        )
        clean_headers = await _ensure_authorization_header(
            headers,
            auth_user=auth_user,
            tier=tier,
            auth_file=auth_file,
            cookies=request_cookies,
        )
        logger.debug("建立流式请求: url=%s, u/%s", url, auth_user)

        account = account_id or (
            str(Path(auth_file).resolve()) if auth_file else hashlib.sha256(
                (compute_session_anchor(request_cookies) or clean_headers.get("Authorization", "")).encode()
            ).hexdigest() + "/" + auth_user
        )
        pool = await self._acquire(account, revision if revision is not None else cookie_id)
        client = pool.client

        resp = None
        try:
            req = client.build_request(
                "POST", url, headers=clean_headers, content=body.encode("utf-8")
            )
            req.headers.pop("accept-encoding", None)
            _mark_dispatched(url)
            resp = await client.send(req, stream=True)
            await _sync_response_cookies(
                resp,
                auth_file=auth_file,
                cookies=request_cookies,
                expected_cookie_id=cookie_id,
            )
            yield ("status", resp.status_code)

            if resp.status_code != 200:
                err_body = await resp.aread()
                yield ("chunk", err_body)
                return

            async for chunk in resp.aiter_bytes():
                if chunk:
                    yield ("chunk", chunk)

        except Exception as exc:
            err_detail = (
                f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            )
            logger.warning("流式传输异常: %s", err_detail)
            yield ("error", err_detail)
        finally:
            try:
                if resp is not None:
                    await resp.aclose()
            finally:
                await self._release(pool)
