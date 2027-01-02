"""V2.4 request identity, thinking and accounting invariants."""

import asyncio
import hmac
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, Request

from aistudio_api.api import dependencies
from aistudio_api.api.responses import to_gemini_usage_metadata
from aistudio_api.api.schemas import (
    GeminiCountTokensRequest,
    GeminiCreateDecisionRequest,
    GeminiGenerateContentRequest,
)
from aistudio_api.application import (
    api_service_gemini as api,
    thinking_settings,
)
from aistudio_api.application.account_rotator import AccountRotator
from aistudio_api.application.chat_service import normalize_gemini_request
from aistudio_api.application.openai_compat import (
    _usage_openai,
    openai_to_gemini_request,
)
from aistudio_api.application.rotator_models import AttemptReservation
from aistudio_api.application.token_estimator import merge_or_estimate_usage
from aistudio_api.config import settings as app_settings
from aistudio_api.domain.errors import RequestError
from aistudio_api.domain.models import Candidate, ModelOutput
from aistudio_api.infrastructure.account.account_store import AccountMeta
from aistudio_api.infrastructure.gateway import model_defaults
from aistudio_api.infrastructure.gateway.client import PreparedRequest
from aistudio_api.infrastructure.gateway.model_discovery import model_discovery
from aistudio_api.infrastructure.gateway.session import SessionContext
from aistudio_api.infrastructure.gateway.wire_parser import (
    merge_usage_snapshots,
    parse_usage_metadata,
)

NEON = "gemini-4-neon"
CARBON = "gemini-4-carbon"
HELIUM = "gemini-helium"
CONTENTS = [{"parts": [{"text": "synthetic input"}]}]


def request(headers, path="/v1/chat/completions"):
    return Request({
        "type": "http", "method": "POST", "path": path, "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": ("172.18.0.2", 3456),
    })


def signed(secret, ts=1000, admin="1"):
    msg = f"{ts}\n{admin}\n42\nPOST\n/v1/chat/completions".encode()
    return {
        "x-relay-source": "sumo-gateway", "x-egg-discord-id": "42",
        "x-egg-is-admin": admin, "x-egg-relay-ts": str(ts),
        "x-egg-relay-sig": hmac.digest(secret.encode(), msg, "sha256").hex(),
        "authorization": "Bearer password",
    }


@pytest.fixture
def auth_settings(monkeypatch):
    settings = SimpleNamespace(web_password="password", api_keys=set())
    monkeypatch.setattr(dependencies, "settings", settings)
    monkeypatch.setattr(model_defaults, "get_configured_api_keys", set)
    monkeypatch.delenv("AISTUDIO_API_KEY", raising=False)
    monkeypatch.delenv("AISTUDIO_API_KEYS", raising=False)
    return settings


@pytest.mark.parametrize("mixed", [False, True])
def test_inference_and_direct_admin_reject_shared_key(monkeypatch, auth_settings, mixed):
    warning = Mock()
    monkeypatch.setattr(dependencies.logger, "warning", warning)
    monkeypatch.setenv("AISTUDIO_API_KEY", " password ")
    if mixed:
        auth_settings.api_keys.add("from-settings")
        monkeypatch.setattr(model_defaults, "get_configured_api_keys", lambda: {"from-yaml"})
        monkeypatch.setenv("AISTUDIO_API_KEYS", " from-env, other ")

    shared = request({"authorization": "Bearer password"})
    with pytest.raises(HTTPException) as exc_info:
        dependencies.require_api_key(shared)
    assert exc_info.value.status_code == 401
    assert any("AISTUDIO_WEB_PASSWORD" in call.args[0] for call in warning.call_args_list)
    assert "password" not in str(warning.call_args_list)
    assert dependencies.trusted_caller(shared) == (False, "")

    if mixed:
        for key in ("from-settings", "from-yaml", "from-env", "other"):
            inference = request({"x-api-key": key})
            dependencies.require_api_key(inference)
            assert dependencies.trusted_caller(inference) == (False, "")


def test_direct_and_signed_identity(monkeypatch, auth_settings):
    settings = auth_settings
    monkeypatch.setattr(dependencies, "time", SimpleNamespace(time=lambda: 1000))
    monkeypatch.delenv("EGG_INTERNAL_RELAY_SECRET", raising=False)
    admin = dependencies.is_trusted_admin_request
    direct = {"x-api-key": "password"}
    assert admin(request(direct))
    assert not admin(request({**direct, "x-egg-anything": "1"}))
    assert not admin(request({**direct, "x-relay-source": "sumo-gateway"}))
    assert admin(request(signed("password", ts=940)))
    assert not admin(request(signed("password", ts=1061)))
    assert not admin(request(signed("password", admin="0")))
    assert not admin(request(signed("password"), path="/other"))
    assert not admin(request({**signed("password"), "x-egg-discord-id": "43"}))
    assert not admin(request({**signed("password"), "x-egg-relay-ts": "bad"}))
    settings.api_keys.add("password")
    assert not admin(request(direct))
    assert not admin(request(signed("password")))
    settings.api_keys.clear()
    monkeypatch.setattr(model_defaults, "get_configured_api_keys", lambda: {"password"})
    assert not admin(request(direct))
    assert not admin(request(signed("password")))
    monkeypatch.setenv("EGG_INTERNAL_RELAY_SECRET", "relay")
    assert admin(request(signed("relay")))
    assert not admin(request(signed("password")))
    settings.web_password = ""
    assert not admin(request(direct))
    assert admin(request(signed("relay")))
    monkeypatch.delenv("EGG_INTERNAL_RELAY_SECRET")
    assert not admin(request(signed("")))


@pytest.mark.parametrize("model", [CARBON, NEON, HELIUM])
@pytest.mark.parametrize("config,expected", [
    (None, [1, None, None, 1]),
    ({"thinkingLevel": "OFF"}, [1, 0]),
    ({"thinking_budget": 0, "level": "HIGH"}, [1, 0]),
    ({"level": "EXTRA_HIGH"}, [1, None, None, 2]),
    ({"level": 999}, [1, None, None, 2]),
    ({"thinkingBudget": -1}, [1, 8192, None, 2]),
    ([1, 8193, None, 6], [1, 8192, None, 2]),
    ([1, 8192, None, 1], [1, 8192, None, 1]),
])
def test_public_thinking_policy(monkeypatch, model, config, expected):
    monkeypatch.setattr(thinking_settings, "level_for", lambda _: "high")
    req = GeminiGenerateContentRequest.model_validate({
        "contents": CONTENTS,
        "generationConfig": {"thinkingConfig": config, "maxOutputTokens": 999999},
    })
    result = normalize_gemini_request(req, f"models/pg-{model}")
    assert result.generation_config_overrides["thinking_config"] == expected
    assert result.generation_config_overrides["max_tokens"] == result.max_tokens == 65536


@pytest.mark.parametrize("model,level", [(CARBON, 1), (NEON, 1), (HELIUM, 4)])
def test_minimal_thinking_falls_back_to_low_only_when_unsupported(model, level):
    req = GeminiGenerateContentRequest.model_validate({
        "contents": CONTENTS,
        "generationConfig": {"thinkingConfig": {"thinkingLevel": "minimal"}},
    })
    result = normalize_gemini_request(req, f"models/pg-{model}")
    assert result.generation_config_overrides["thinking_config"] == [1, None, None, level]


def test_capability_suffixes_and_admin(monkeypatch):
    monkeypatch.setattr(model_discovery, "get_cached_model_info", lambda _: {
        "thinkingLevelNames": ["minimal", "low", "medium", "high", "xhigh"],
    })
    monkeypatch.setattr(thinking_settings, "level_for", lambda _: "high")
    req = GeminiGenerateContentRequest.model_validate({"contents": CONTENTS})

    def wire(suffix="", admin=False):
        normalized = normalize_gemini_request(req, "pg-" + NEON + suffix, is_admin=admin)
        assert normalized.model == "models/" + NEON
        return normalized.generation_config_overrides["thinking_config"]

    assert wire("-minimal") == [1, None, None, 4]
    assert wire("-off") == [1, 0]
    assert wire("-extra-high") == wire("-xhigh") == wire("-99") == [1, None, None, 2]
    assert wire(admin=True) == [1, None, None, 3]
    assert wire("-xhigh", True) == [1, None, None, 6]


@pytest.mark.parametrize("fields,expected", [
    ({"reasoning_effort": "off"}, [1, 0]),
    ({"reasoning_effort": 9}, [1, None, None, 2]),
    ({"thinking_config": {"thinking_budget": -1}}, [1, 8192, None, 2]),
])
def test_openai_thinking(fields, expected):
    model, payload, _ = openai_to_gemini_request({
        "model": NEON, "messages": [{"role": "user", "content": "hello"}], **fields,
    })
    req = GeminiGenerateContentRequest.model_validate(payload)
    assert normalize_gemini_request(req, model).generation_config_overrides["thinking_config"] == expected


def test_usage_never_regresses_and_estimates_only_missing_components():
    usage = parse_usage_metadata([100, 22, 110, 8])
    usage = merge_usage_snapshots(usage, parse_usage_metadata([3, None, 120]))
    usage = merge_usage_snapshots(usage, parse_usage_metadata([None, 0, None, 1]))
    filled = merge_or_estimate_usage(usage, est_input=800, visible_text="a" * 200,
                                     thinking_text="b" * 20)
    assert filled["cached_tokens"] == 8
    assert filled["upstream_total_tokens"] == 120
    assert filled["completion_tokens_details"]["raw_reasoning_tokens"] is None
    assert filled["completion_tokens"] == 27
    metadata = to_gemini_usage_metadata(filled).model_dump()
    assert metadata["candidatesTokenCount"] == 22
    assert metadata["thoughtsTokenCount"] == 5
    assert _usage_openai({"usageMetadata": metadata}) == {
        "prompt_tokens": 100, "completion_tokens": 27, "total_tokens": 127,
    }


@pytest.fixture
def accounts(monkeypatch):
    monkeypatch.setattr(app_settings, "min_launch_interval_sec", 0)
    monkeypatch.setattr(app_settings, "persist_rotator", False)
    items = {key: AccountMeta(key, key, None, "", tier=tier, cookie_id="new")
             for key, tier in (("p", "Pro"), ("u", "Ultra"))}
    items["u"].enabled = False
    svc = SimpleNamespace(
        list_accounts=lambda: list(items.values()), get_account=items.get,
        get_active_account=lambda: items["p"],
        is_cookie_generation_current=lambda key, c: c == items[key].cookie_id,
    )
    rot = AccountRotator(svc)
    monkeypatch.setattr(rot, "_schedule_debounced_save", Mock())
    monkeypatch.setattr(api.runtime_state, "rotator", rot)
    monkeypatch.setattr(api.runtime_state, "account_service", svc)
    monkeypatch.setattr(api.runtime_state, "record", Mock())
    return rot


@pytest.fixture
def upstream(accounts, monkeypatch):
    async def bind(lease: AttemptReservation):
        assert not lease.released and accounts.get_in_flight(lease.account_id) == 1
        account = api.runtime_state.account_service.get_account(lease.account_id)
        return SessionContext(account_id=account.id, tier=account.tier, cookie_id=account.cookie_id)

    monkeypatch.setattr(api, "bind_reserved_account", AsyncMock(side_effect=bind))
    ctx = SessionContext(account_id="p", tier="Pro", cookie_id="new")
    monkeypatch.setattr(api, "ensure_active_account", AsyncMock(return_value=ctx))
    monkeypatch.setattr(api, "try_switch_account", AsyncMock(return_value=True))

    async def prepare(**kwargs):
        return PreparedRequest(url="https://example.test", headers={}, body="[]", ctx=kwargs["ctx"])

    return SimpleNamespace(
        prepare_request=AsyncMock(side_effect=prepare),
        prepare_decision_request=AsyncMock(side_effect=prepare),
        create_decision=AsyncMock(return_value={"answers": {}, "usage": {"total_tokens": 20}}),
        generate_content=AsyncMock(return_value=ModelOutput(candidates=[Candidate(text="ok")])),
    )


async def generate(client, *, stream=True):
    req = GeminiGenerateContentRequest.model_validate({"contents": CONTENTS})
    return await api.handle_gemini_generate_content(NEON, req, client, stream=stream)


@pytest.mark.parametrize("stop", [True, False])
async def test_stream_interruption_settles_once(accounts, upstream, stop):
    async def events(**kwargs):
        yield "usage", parse_usage_metadata([30, 11, 41])
        yield "usage", parse_usage_metadata([None, None, 25])
        yield "thinking", "abcd"
        raise RequestError(503, "interrupted")

    upstream.stream_generate_content = events
    stream = (await generate(upstream)).body_iterator
    assert "abcd" in await anext(stream)
    assert accounts.evaluate_account_model_bucket("p", NEON, "Pro")["inflight_reqs"] == 1
    if not stop:
        assert '"error"' in await anext(stream)
    await stream.aclose()
    row = accounts.get_account_stats("p").get_model_daily(NEON)
    assert row.requests == row.partial_cancelled == row.billable_used == 1
    assert row.errors == int(not stop)
    assert row.success == 0
    assert row.total_tokens == 42
    assert not accounts._model_inflight_reqs and not accounts._model_inflight_toks
    api.try_switch_account.assert_not_awaited()
    accounts._schedule_debounced_save.assert_called_once()


@pytest.mark.parametrize("streaming", [True, False])
async def test_cancel_before_generation_only_releases_reservation(accounts, upstream, streaming):
    started = asyncio.Event()

    async def pending(**kwargs):
        started.set()
        await asyncio.Event().wait()

    async def events(**kwargs):
        yield "usage", parse_usage_metadata([20, 0, 20])
        yield "thought_signature", "only"
        await pending()

    upstream.stream_generate_content = events
    upstream.generate_content = pending
    task = asyncio.create_task(anext((await generate(upstream)).body_iterator)
                               if streaming else generate(upstream, stream=False))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert accounts.get_account_stats("p").total_requests == 0
    assert not accounts._model_inflight_reqs and not accounts._model_inflight_toks


async def test_stale_success_is_billable_but_does_not_clear_auth(accounts, upstream):
    stats = accounts.get_account_stats("p")

    async def complete(**kwargs):
        # Invalidate credentials after dispatch, while the upstream RPC is in flight.
        api.runtime_state.account_service.get_account("p").cookie_id = "rotated"
        stats.auth_errors = 2
        return ModelOutput(
            candidates=[Candidate(text="abcd", thinking="abcdefgh")],
            usage=parse_usage_metadata([20, 6, 26]),
        )

    upstream.generate_content.side_effect = complete
    result = await generate(upstream, stream=False)
    assert result.usageMetadata.totalTokenCount == 28
    assert stats.auth_errors == 2
    assert stats.get_model_daily(NEON).billable_used == 1
    assert stats.get_model_daily(NEON).total_tokens == 28


@pytest.mark.parametrize("kind", ["stream", "nonstream", "decisions"])
async def test_stale_reservation_rebinds_and_resigns_pro(accounts, upstream, kind):
    service = api.runtime_state.account_service
    pro, ultra = service.get_account("p"), service.get_account("u")
    pro.enabled, ultra.enabled = False, True
    prepare = upstream.prepare_decision_request if kind == "decisions" else upstream.prepare_request

    async def sign(**kwargs):
        ctx = kwargs["ctx"]
        if ctx.account_id == "u":
            # Credentials changed during signing. Never dispatch this prepared RPC.
            ultra.cookie_id = "rotated"
            ultra.enabled, pro.enabled = False, True
        return PreparedRequest(url="https://example.test", headers={}, body="[]", ctx=ctx)

    prepare.side_effect = sign

    async def events(**kwargs):
        assert kwargs["prepared"].ctx.account_id == "p"
        yield "body", "ok"

    upstream.stream_generate_content = events
    if kind == "decisions":
        req = GeminiCreateDecisionRequest.model_validate({
            "model": NEON, "input": "q", "questions": {"q": {"type": "yes_no", "instructions": "yes?"}},
        })
        await api.handle_gemini_decisions(req, upstream)
        upstream.create_decision.assert_awaited_once()
        assert upstream.create_decision.await_args.kwargs["prepared"].ctx.account_id == "p"
    else:
        response = await generate(upstream, stream=kind == "stream")
        if kind == "stream":
            chunks = [chunk async for chunk in response.body_iterator]
            assert "ok" in chunks[0]
        else:
            upstream.generate_content.assert_awaited_once()
            assert upstream.generate_content.await_args.kwargs["prepared"].ctx.account_id == "p"
    assert [call.kwargs["ctx"].account_id for call in prepare.await_args_list] == ["u", "p"]
    leases = [call.args[0] for call in api.bind_reserved_account.await_args_list]
    assert [lease.account_id for lease in leases] == ["u", "p"]
    assert all(lease.released for lease in leases)
    assert accounts.get_in_flight("p") == accounts.get_in_flight("u") == 0
    assert accounts.get_account_stats("p").total_success == 1
    assert accounts.get_account_stats("u").total_requests == 0


async def test_count_tokens_does_not_reserve_or_bill(accounts, upstream, monkeypatch):
    reserve = AsyncMock(wraps=accounts.reserve_attempt)
    monkeypatch.setattr(accounts, "reserve_attempt", reserve)
    upstream.count_tokens = AsyncMock(return_value={"totalTokens": 4})
    req = GeminiCountTokensRequest.model_validate({"contents": CONTENTS})
    await api.handle_gemini_count_tokens(NEON, req, upstream)
    api.ensure_active_account.assert_awaited_once_with(0, model="models/" + NEON)
    assert accounts.get_account_stats("p").total_requests == 0
    reserve.assert_not_awaited()
    api.bind_reserved_account.assert_not_awaited()
