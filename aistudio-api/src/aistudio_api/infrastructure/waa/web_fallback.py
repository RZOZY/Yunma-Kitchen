"""Offline MakerSuite fixtures and an optional application-provided runner."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from aistudio_api.domain.errors import TransportError
from aistudio_api.infrastructure.waa.daemon import account_worker_key

if TYPE_CHECKING:
    from aistudio_api.infrastructure.waa.signer import WaaSigningResult


def handle_web_mock_rpc(
    url: str, body: str = ""  # noqa: ARG001 - local fixtures ignore request bodies
) -> tuple[int, dict[str, str], str] | None:
    """Return a local JSPB fixture without executing or logging the request."""
    service, _, method = urlsplit(url).path.rstrip("/").rpartition("/")
    if service.rsplit("/", 1)[-1].rsplit(".", 1)[-1] != "MakerSuiteService":
        return None
    if method in {"SavePrompt", "CreatePrompt"}:
        response = [["prompts/local-mock"]]
    elif method == "GenerateContent":
        response = [[[[[[""]], "model"], 1]]]
    else:
        return None
    return (
        200,
        {"Content-Type": "application/json+protobuf; charset=utf-8", "Cache-Control": "no-store"},
        json.dumps(response, separators=(",", ":")),
    )


build_web_mock_response = handle_web_mock_rpc


class WebPageFallbackSigner:
    """Run an explicitly provided adapter without exposing browser credentials."""

    def __init__(
        self, page_runner: Callable[..., Awaitable[WaaSigningResult]] | None = None
    ) -> None:
        self.page_runner = page_runner

    @classmethod
    def from_env(cls) -> WebPageFallbackSigner | None:
        if os.getenv("AISTUDIO_WAA_WEB_FALLBACK", "1").strip().lower() in {
            "0", "off", "false", "no",
        }:
            return None
        return cls()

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
        auth_file: str | None = None,  # noqa: ARG002 - match the IPC interface
    ) -> WaaSigningResult:
        if self.page_runner is None:
            raise TransportError("web fallback page runner not configured")

        from aistudio_api.infrastructure.waa.signer import WaaSigningResult

        key = account_worker_key(cookies, auth_user)
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        result = await self.page_runner(
            account_key=key,
            digest=digest,
            auth_user=auth_user,
            tier=tier,
            model=model,
            prompt=prompt,
            wire_contents=wire_contents,
            force_recreate=force_recreate,
        )
        if (
            not isinstance(result, WaaSigningResult)
            or result.account_key != key
            or result.digest != digest
            or not result.proof
        ):
            raise TransportError("invalid web fallback result for request")
        return replace(result, mode="web_fallback")
