"""AI Studio client gateway."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import aclosing
from dataclasses import dataclass, field

from aistudio_api.config import DEFAULT_TEXT_MODEL
from aistudio_api.domain.errors import (
    SessionExpiredError,
    TransportError,
    classify_error,
    is_html_payload,
    is_login_redirect_payload,
)
from aistudio_api.domain.models import ModelOutput
from aistudio_api.infrastructure.account.cookie_parser import get_tier_header_value
from aistudio_api.infrastructure.gateway.egress_gate import require_egress
from aistudio_api.infrastructure.gateway.headers import (
    merge_header_case_insensitive,
)
from aistudio_api.infrastructure.gateway.session import (
    DEFAULT_UPSTREAM_HEADERS,
    GatewaySession,
    SessionContext,
    get_count_tokens_url,
    get_create_decision_url,
    get_generate_content_url,
)
from aistudio_api.infrastructure.gateway.transport import track_rpc
from aistudio_api.infrastructure.gateway.wire_codec import (
    encode_count_tokens_body,
    encode_decision_request_body,
    encode_request_body,
    extract_decision_digest_contents,
)
from aistudio_api.infrastructure.gateway.wire_parser import (
    parse_count_tokens_response,
    parse_decision_response,
    parse_text_output,
)
from aistudio_api.infrastructure.gateway.wire_types import AistudioContent
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("client")


@dataclass(slots=True)
class PreparedRequest:
    url: str
    headers: dict[str, str]
    body: str
    model: str = ""
    snapshot: str = ""
    ctx: SessionContext | None = None
    pool_state: str = ""
    signing_mode: str = ""
    rpc_dispatched: bool = field(default=False, init=False)
    has_meaningful_generation: bool = field(default=False, init=False)
    usage_accounted: bool = field(default=False, init=False)


class AIStudioClient:
    def __init__(self):
        from aistudio_api.infrastructure.gateway.streaming import StreamingGateway

        self._session = GatewaySession()
        self._streaming_gateway = StreamingGateway(session=self._session)
        self.last_prepared_request: PreparedRequest | None = None

    @property
    def session(self) -> GatewaySession:
        """Expose active gateway session facade."""
        return self._session

    async def warmup(self) -> None:
        """初始化活跃账号会话。"""
        if self._session is not None:
            await self._session.ensure_ready()
            logger.info("网关会话已就绪")

    async def switch_auth(self, auth_file: str | None) -> None:
        if self._session is not None:
            await self._session.switch_auth(auth_file)

    async def close(self) -> None:
        """关闭会话与传输层连接。"""
        if self._session is not None:
            await self._session.close()

    async def prepare_request(
        self,
        prompt: str = "",
        model: str = DEFAULT_TEXT_MODEL,
        images: list[tuple[str, str]] | None = None,
        contents: list[AistudioContent] | None = None,
        system_instruction: str | None = None,
        system_instruction_content: AistudioContent | None = None,
        tools: list[list] | None = None,
        tool_config: list[object] | None = None,
        safety_settings: list[list] | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        max_tokens: int | None = None,
        generation_config_overrides: dict | None = None,
        force_recreate_signer: bool = False,
        ctx: SessionContext | None = None,
    ) -> PreparedRequest:
        require_egress()
        active_ctx = (
            ctx
            if isinstance(ctx, SessionContext)
            else await self._session.ensure_ready()
        )
        effective_contents = contents or [
            AistudioContent.from_user_prompt(prompt=prompt, images=images)
        ]
        if force_recreate_signer:
            snapshot = await self._session.generate_snapshot(
                effective_contents,
                ctx=active_ctx,
                model=model,
                force_recreate=True,
            )
        else:
            snapshot = await self._session.generate_snapshot(
                effective_contents, ctx=active_ctx, model=model
            )
        body = encode_request_body(
            model=model,
            prompt=prompt,
            contents=effective_contents,
            system_instruction=system_instruction,
            system_instruction_content=system_instruction_content,
            tools=tools,
            tool_config=tool_config,
            safety_settings=safety_settings,
            images=images,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            max_tokens=max_tokens,
            generation_config_overrides=generation_config_overrides,
            snapshot=snapshot,
        )
        headers = self._build_upstream_headers(active_ctx)
        prepared = PreparedRequest(
            url=get_generate_content_url(),
            headers=headers,
            body=body,
            model=model,
            snapshot=snapshot,
            ctx=active_ctx,
            pool_state=active_ctx.pool_state,
            signing_mode=active_ctx.signing_mode,
        )
        logger.debug(
            "请求签名完成: model=%s, proof_len=%d, body_len=%d",
            prepared.model,
            len(prepared.snapshot),
            len(prepared.body),
        )
        self.last_prepared_request = prepared
        return prepared

    async def stream_generate_content(
        self,
        *,
        model: str = DEFAULT_TEXT_MODEL,
        contents: list[AistudioContent] | None = None,
        system_instruction_content: AistudioContent | None = None,
        tools: list[list] | None = None,
        tool_config: list[object] | None = None,
        safety_settings: list[list] | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        max_tokens: int | None = None,
        generation_config_overrides: dict | None = None,
        force_recreate_signer: bool = False,
        prepared: PreparedRequest | None = None,
    ):
        effective_prep = prepared or await self.prepare_request(
            model=model,
            contents=contents,
            system_instruction_content=system_instruction_content,
            tools=tools,
            tool_config=tool_config,
            safety_settings=safety_settings,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            max_tokens=max_tokens,
            generation_config_overrides=generation_config_overrides,
            force_recreate_signer=force_recreate_signer,
        )
        require_egress()
        async with aclosing(
            self._streaming_gateway.stream_chat(
                request=effective_prep,
                model=model,
            )
        ) as events:
            # Dispatch precedes the first event. Never carry a ContextVar token
            # across yield: OpenAI preflight can resume the stream in another task.
            with track_rpc(effective_prep):
                first = await anext(events, None)
            if first is None:
                return
            yield first
            async for event in events:
                yield event

    async def _send_prepared(self, prepared: PreparedRequest) -> tuple[int, bytes]:
        require_egress()
        with track_rpc(prepared):
            return await self._session.send_request(
                body=prepared.body, url=prepared.url, headers=prepared.headers, ctx=prepared.ctx,
            )

    async def generate_content(
        self,
        *,
        model: str = DEFAULT_TEXT_MODEL,
        contents: list[AistudioContent] | None = None,
        system_instruction_content: AistudioContent | None = None,
        tools: list[list] | None = None,
        tool_config: list[object] | None = None,
        safety_settings: list[list] | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        max_tokens: int | None = None,
        generation_config_overrides: dict | None = None,
        force_recreate_signer: bool = False,
        prepared: PreparedRequest | None = None,
    ) -> ModelOutput:
        if prepared is not None:
            effective_prep = prepared
            logger.debug("重放已签名请求: model=%s", model)
        else:
            logger.debug("构建生成请求: model=%s", model)
            effective_prep = await self.prepare_request(
                model=model,
                contents=contents,
                system_instruction_content=system_instruction_content,
                tools=tools,
                tool_config=tool_config,
                safety_settings=safety_settings,
                temperature=temperature,
                top_p=top_p,
                top_k=top_k,
                max_tokens=max_tokens,
                generation_config_overrides=generation_config_overrides,
                force_recreate_signer=force_recreate_signer,
            )
        status, raw = await self._send_prepared(effective_prep)
        raw_text = raw.decode("utf-8", errors="replace")
        if status != 200:
            raise classify_error(status, raw_text)
        if not raw_text.strip():
            raise TransportError("empty 200 body (connection truncated)")
        if is_login_redirect_payload(raw_text):
            raise SessionExpiredError("登录态已失效: 被重定向至 Google 登录页")
        if is_html_payload(raw_text):
            raise TransportError("upstream returned HTML error page on HTTP 200")
        output = parse_text_output(raw_text)
        output.model = model
        return output

    def _build_upstream_headers(self, ctx: SessionContext) -> dict[str, str]:
        headers = dict(DEFAULT_UPSTREAM_HEADERS)
        dyn_headers = ctx.signer_headers
        get_ctx_headers = getattr(self._session, "get_signer_headers", None)
        if not dyn_headers and callable(get_ctx_headers):
            dyn_headers = get_ctx_headers(ctx)
        if isinstance(dyn_headers, dict):
            for k, v in dyn_headers.items():
                if k.lower() not in ("cookie", "authorization", "x-aistudio-g1-tier"):
                    merge_header_case_insensitive(headers, str(k), str(v))
        tier = get_tier_header_value(ctx.tier)
        if tier:
            merge_header_case_insensitive(headers, "X-AIStudio-G1-Tier", tier)
        merge_header_case_insensitive(headers, "X-Goog-AuthUser", ctx.auth_user)
        return headers

    async def prepare_decision_request(
        self,
        *,
        model: str = "models/gemini-decision-1",
        raw_input: str | dict[str, object] | Sequence[object],
        questions: dict[str, dict[str, object]],
        temperature: float | None = None,
        force_recreate_signer: bool = False,
        ctx: SessionContext | None = None,
    ) -> PreparedRequest:
        require_egress()
        active_ctx = (
            ctx
            if isinstance(ctx, SessionContext)
            else await self._session.ensure_ready()
        )
        digest_contents = extract_decision_digest_contents(raw_input)
        if force_recreate_signer:
            snapshot = await self._session.generate_snapshot(
                digest_contents,
                ctx=active_ctx,
                model=model,
                force_recreate=True,
            )
        else:
            snapshot = await self._session.generate_snapshot(
                digest_contents, ctx=active_ctx, model=model
            )
        body = encode_decision_request_body(
            model=model,
            raw_input=raw_input,
            questions=questions,
            temperature=temperature,
            snapshot=snapshot,
        )
        headers = self._build_upstream_headers(active_ctx)
        prepared = PreparedRequest(
            url=get_create_decision_url(),
            headers=headers,
            body=body,
            model=model,
            snapshot=snapshot,
            ctx=active_ctx,
            pool_state=active_ctx.pool_state,
            signing_mode=active_ctx.signing_mode,
        )
        self.last_prepared_request = prepared
        return prepared

    async def create_decision(
        self,
        *,
        model: str = "models/gemini-decision-1",
        raw_input: str | dict[str, object] | Sequence[object] = "",
        questions: dict[str, dict[str, object]] | None = None,
        temperature: float | None = None,
        force_recreate_signer: bool = False,
        prepared: PreparedRequest | None = None,
    ) -> dict[str, object]:
        effective_prep = prepared or await self.prepare_decision_request(
            model=model,
            raw_input=raw_input,
            questions=questions or {},
            temperature=temperature,
            force_recreate_signer=force_recreate_signer,
        )
        status, raw = await self._send_prepared(effective_prep)
        raw_text = raw.decode("utf-8", errors="replace")
        if status != 200:
            raise classify_error(status, raw_text)
        if not raw_text.strip():
            raise TransportError("empty 200 body (connection truncated)")
        if is_login_redirect_payload(raw_text):
            raise SessionExpiredError("登录态已失效: 被重定向至 Google 登录页")
        if is_html_payload(raw_text):
            raise TransportError("upstream returned HTML error page on HTTP 200")
        return parse_decision_response(raw_text)

    async def count_tokens(
        self,
        *,
        model: str = DEFAULT_TEXT_MODEL,
        contents: list[AistudioContent],
        ctx: SessionContext | None = None,
    ) -> dict[str, object]:
        require_egress()
        active_ctx = (
            ctx
            if isinstance(ctx, SessionContext)
            else await self._session.ensure_ready()
        )
        body = encode_count_tokens_body(model=model, contents=contents)
        headers = self._build_upstream_headers(active_ctx)
        require_egress()
        status, raw = await self._session.send_request(
            body=body,
            url=get_count_tokens_url(),
            headers=headers,
            ctx=active_ctx,
        )
        raw_text = raw.decode("utf-8", errors="replace")
        if status != 200:
            raise classify_error(status, raw_text)
        if not raw_text.strip():
            raise TransportError("empty 200 body (connection truncated)")
        if is_login_redirect_payload(raw_text):
            raise SessionExpiredError("登录态已失效: 被重定向至 Google 登录页")
        if is_html_payload(raw_text):
            raise TransportError("upstream returned HTML error page on HTTP 200")
        return parse_count_tokens_response(raw_text)


__all__ = ["AIStudioClient", "PreparedRequest"]
