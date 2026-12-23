"""Local WAA proof signing client over multiplexed stdio IPC."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from aistudio_api.config import settings
from aistudio_api.domain.errors import (
    AccountRestrictedError,
    AistudioError,
    ModelLockedError,
    SessionExpiredError,
    TransportError,
    is_account_restricted_payload,
    is_account_verification_required_payload,
    is_login_redirect_payload,
    is_model_unlocked_error_payload,
    is_region_restricted_payload,
)
from aistudio_api.infrastructure.account.cookie_parser import (
    build_signer_cookie_payload,
    get_tier_header_value,
)
from aistudio_api.infrastructure.gateway.wire_types import (
    AistudioContent,
    _normalize_standard_base64,
)
from aistudio_api.infrastructure.utils.logger import get_logger
from aistudio_api.infrastructure.waa.daemon import (
    LocalSignerProcess,
    SignerProcessPool,
    account_worker_key,
    mock_upstream_signer_disabled,
    get_signer_process,
)
from aistudio_api.infrastructure.waa.web_fallback import WebPageFallbackSigner

logger = get_logger("waa.signer")


def extract_content_digest(contents: list[AistudioContent]) -> tuple[str, str]:
    """Strictly extract contents for SHA-256 digest calculation.

    Follows Google AI Studio frontend logic (live_m=_b.js: _.gD / _.jn / _.VC):
    1. Only extracts contents (field 2), never includes system_instruction
    2. Parts: text -> getText(), inline_data -> data.Fe(), file -> getId()
    3. Joined by single space " " and hashed with sha256.
    Returns (prompt_string, sha256_hexdigest).
    """
    hash_parts: list[str] = []
    for content in contents:
        for part in content.parts:
            if part.file_id is not None:
                hash_parts.append(str(part.file_id))
            elif part.inline_data is not None:
                hash_parts.append(_normalize_standard_base64(str(part.inline_data[1])))
            elif (
                part.function_call is not None
                or part.function_response is not None
                or part.executable_code is not None
                or part.code_execution_result is not None
                or part.video_metadata is not None
            ):
                hash_parts.append("")
            elif part.text is not None:
                hash_parts.append(str(part.text))
            else:
                hash_parts.append("")
    prompt = " ".join(hash_parts)
    content_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return prompt, content_hash


# waa-signer 初始化阶段（拉 AI Studio 页面 / Waa/Create / 日志上下文）常见的
# 瞬时网络故障特征。命中这些就值得重试；真正的 WAA 逻辑错误不该重试。
_TRANSIENT_WAA_MARKERS = (
    "eof",  # 覆盖 EOF / unexpected EOF
    "connection reset",
    "connection refused",
    "broken pipe",
    "i/o timeout",
    "stream error",
    "no route to host",
    "network is unreachable",
)


def _is_transient_waa_error(message: str) -> bool:
    """该 WAA 签名错误是否属于可重试的瞬时网络故障。"""
    text = (message or "").lower()
    return any(marker in text for marker in _TRANSIENT_WAA_MARKERS)


@dataclass(frozen=True, slots=True)
class WaaSigningResult:
    proof: str
    headers: Mapping[str, str]
    pool_state: str
    digest: str
    account_key: str
    mode: str = "local_ipc"

    def __post_init__(self) -> None:
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))


class _Snapshots:
    def __init__(self) -> None:
        self._snapshots: dict[str, WaaSigningResult] = {}
        self._latest: ContextVar[WaaSigningResult | None] = ContextVar("waa_latest", default=None)

    def _remember(self, result: WaaSigningResult) -> WaaSigningResult:
        self._snapshots[result.account_key] = result
        self._latest.set(result)
        return result

    @property
    def snapshots(self) -> Mapping[str, WaaSigningResult]:
        return MappingProxyType(self._snapshots.copy())

    @property
    def last_headers(self) -> Mapping[str, str]:
        result = self._latest.get()
        return result.headers if result else MappingProxyType({})

    @property
    def last_pool_state(self) -> str:
        result = self._latest.get()
        return result.pool_state if result else ""

    # Legacy tests can seed task-local state without publishing shared snapshots.
    @last_headers.setter
    def last_headers(self, headers: Mapping[str, str]) -> None:
        current = self._latest.get() or WaaSigningResult("", {}, "", "", "")
        self._latest.set(replace(current, headers=headers))

    @last_pool_state.setter
    def last_pool_state(self, state: str) -> None:
        current = self._latest.get() or WaaSigningResult("", {}, "", "", "")
        self._latest.set(replace(current, pool_state=state))

    async def close(self) -> None:
        self._snapshots.clear()
        self._latest.set(None)


class LocalIpcProofSigner(_Snapshots):
    """Signs requests via the local SpiderMonkey 152 waa-signer stdio IPC child."""

    def __init__(
        self,
        process: LocalSignerProcess | None = None,
        timeout: float = 95.0,
    ) -> None:
        super().__init__()
        self._process = process or get_signer_process()
        self.timeout = timeout

    async def mint_proof(self, **kwargs: Any) -> str:
        return (await self.mint_proof_with_context(**kwargs)).proof

    async def mint_proof_with_context(
        self,
        *,
        cookies: dict[str, str],
        auth_user: str = "0",
        tier: str | None = None,
        model: str = "models/gemini-3.8-flash",
        prompt: str = "",
        wire_contents: list[Any] | None = None,
        force_recreate: bool = False,
        auth_file: str | None = None,
    ) -> WaaSigningResult:
        """Request WAA proof from local waa-signer over stdio IPC."""
        cookie_payload = build_signer_cookie_payload(cookies, auth_file=auth_file)
        if not cookie_payload:
            raise ValueError("Cannot mint proof: cookies are empty")

        key = account_worker_key(cookies, auth_user)
        g1_tier = get_tier_header_value(tier) or ""
        # Align with GGGateway / Playground Executor: bootstrap WAA on universal gemini-3.8-flash
        bootstrap_model = "models/gemini-3.8-flash"

        payload: dict[str, object] = {
            "cookies": cookie_payload,
            "authUser": int(auth_user) if auth_user.isdigit() else 0,
            "g1Tier": g1_tier,
            "model": bootstrap_model,
            "prompt": prompt,
        }
        if settings.proxy_url:
            payload["proxy"] = settings.proxy_url
        if wire_contents is not None:
            payload["wireContents"] = wire_contents
        if force_recreate:
            payload["forceRecreate"] = True

        max_attempts = 2
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                t0 = time.perf_counter()
                if isinstance(self._process, SignerProcessPool):
                    data = await self._process.request(
                        "proof.mint", payload, timeout=self.timeout,
                        account_key=key,
                    )
                else:
                    data = await self._process.request("proof.mint", payload, timeout=self.timeout)
                elapsed_ms = (time.perf_counter() - t0) * 1000

                if not data.get("ok") or not data.get("proof"):
                    err_msg = str(data.get("error") or "unknown local IPC signer error")
                    if (
                        "隔离登录态失效" in err_msg
                        or "accounts.google.com" in err_msg.lower()
                        or is_login_redirect_payload(err_msg)
                    ):
                        raise SessionExpiredError(f"WAA 签名检测登录态失效: {err_msg}")
                    if is_model_unlocked_error_payload(err_msg):
                        raise ModelLockedError(err_msg)
                    if is_account_restricted_payload(err_msg):
                        raise AccountRestrictedError(
                            f"AI Studio 账号服务受限: {err_msg}"
                        )
                    raise TransportError(f"Local proof minting failed: {err_msg}")

                proof = str(data["proof"])
                raw_headers = data.get("headers")
                if isinstance(raw_headers, dict):
                    headers = {str(k): str(v) for k, v in raw_headers.items()}
                else:
                    headers = {}
                pool_state = str(data.get("poolState") or "unknown")
                logger.debug(
                    "本地 IPC 生成 WAA 签名成功: pool=%s, len=%d, headers=%d, 耗时=%.1fms",
                    pool_state,
                    len(proof),
                    len(headers),
                    elapsed_ms,
                )
                return self._remember(WaaSigningResult(
                    proof, headers, pool_state, hashlib.sha256(prompt.encode()).hexdigest(), key
                ))
            except (SessionExpiredError, AccountRestrictedError):
                raise
            except TransportError as exc:
                # 说明：这里只放行「网络层临时错误」重试。
                # waa-signer 初始化时要用自己的 Firefox 模拟 transport 去请求
                # aistudio.google.com / waa-pa.clients6.google.com / alkalimakersuite，
                # 这些请求偶发 EOF（对端建连后直接关），属于典型的瞬时故障，
                # 重试一次基本都能成功。真正的 WAA 逻辑错误仍然立刻抛出。
                msg = str(exc)
                if "Local proof minting failed:" in msg and not _is_transient_waa_error(msg):
                    raise
                last_error = exc
                logger.warning(
                    "本地 IPC 签名通信失败 (%d/%d): %s",
                    attempt,
                    max_attempts,
                    exc,
                )
                if attempt < max_attempts:
                    # 网络抖动给它多一点恢复时间
                    await asyncio.sleep(0.6 if "Local proof minting failed:" in msg else 0.2)
            except AistudioError:
                raise
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "请求本地 IPC 签名异常 (%d/%d): %s",
                    attempt,
                    max_attempts,
                    exc,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(0.2)

        raise TransportError(
            f"Local proof minting failed after {max_attempts} attempts: {last_error}"
        )


class WaaSigner(_Snapshots):
    def __init__(self, process: LocalSignerProcess | None = None, *,
                 web_fallback: Any = None, fallback_signer: Any = None) -> None:
        super().__init__()
        self._ipc_signer = LocalIpcProofSigner(process=process)
        self._latest = self._ipc_signer._latest
        self._web_fallback = web_fallback or fallback_signer or WebPageFallbackSigner.from_env()

    async def close(self) -> None:
        await super().close()
        await self._ipc_signer.close()

    async def generate_snapshot_with_headers(
        self,
        contents: list[AistudioContent],
        cookies: dict[str, str],
        auth_user: str = "0",
        tier: str = "Free",
        model: str = "models/gemini-3.8-flash",
        force_recreate: bool = False,
        auth_file: str | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Generate fresh WAA proof token along with dynamic session headers."""
        result = await self.generate_snapshot_with_context(
            contents=contents,
            cookies=cookies,
            auth_user=auth_user,
            tier=tier,
            model=model,
            force_recreate=force_recreate,
            auth_file=auth_file,
        )
        return result.proof, dict(result.headers)

    async def generate_snapshot(self, *args: Any, **kwargs: Any) -> str:
        return (await self.generate_snapshot_with_context(*args, **kwargs)).proof

    async def generate_snapshot_with_context(
        self,
        contents: list[AistudioContent],
        cookies: dict[str, str],
        auth_user: str = "0",
        tier: str = "Free",
        model: str = "models/gemini-3.8-flash",
        force_recreate: bool = False,
        auth_file: str | None = None,
    ) -> WaaSigningResult:
        """Compute content hash and generate fresh WAA proof token."""
        prompt, content_hash = extract_content_digest(contents)
        if mock_upstream_signer_disabled():
            return self._remember(WaaSigningResult(
                proof="mock-waa-proof", headers={"x-goog-mock-waa": "1"},
                pool_state="mock", digest=content_hash,
                account_key=account_worker_key(cookies, auth_user), mode="mock",
            ))
        wire_contents = [c.to_wire() for c in contents]
        logger.debug(
            "计算请求摘要: hash=%s, prompt_len=%d, u/%s",
            content_hash[:8],
            len(prompt),
            auth_user,
        )

        params = {
            "cookies": cookies,
            "auth_user": auth_user,
            "tier": tier,
            "model": model,
            "prompt": prompt,
            "wire_contents": wire_contents,
            "force_recreate": force_recreate,
            "auth_file": auth_file,
        }
        try:
            result = await self._ipc_signer.mint_proof_with_context(**params)
        except (TransportError, TimeoutError, OSError) as exc:
            message = str(exc)
            if (self._web_fallback is None or is_login_redirect_payload(message)
                    or is_account_restricted_payload(message)
                    or is_account_verification_required_payload(message)
                    or is_region_restricted_payload(message)
                    or is_model_unlocked_error_payload(message)
                    or any(s in message.lower() for s in (
                        "401", "403", "429", "unauthorized", "forbidden", "permission denied",
                        "unauthenticated", "accounts.google.com", "登录态", "地区限制",
                    ))):
                raise
            recoverable = (
                isinstance(exc, OSError)
                or _is_transient_waa_error(message)
                or any(marker in message.lower() for marker in (
                    "waabridge", "vm failure", "vm error", "vm failed", "spidermonkey",
                    "ipc", "timeout", "timed out", "transport", "worker exited",
                ))
            )
            if not recoverable:
                raise
            result = await self._web_fallback.mint_proof_with_context(**params)
            result = replace(result, mode="web_fallback")
        return self._remember(result)
