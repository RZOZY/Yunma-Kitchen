import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from aistudio_api.application import account_orchestrator, api_service_gemini as gemini
from aistudio_api.domain.errors import ModelLockedError
from aistudio_api.infrastructure.account import account_store, cookie_parser
from aistudio_api.infrastructure.gateway.session import GatewaySession, SessionContext
from aistudio_api.infrastructure.gateway.transport import HTTPStreamTransport
from aistudio_api.infrastructure.waa.signer import WaaSigner, WaaSigningResult
from aistudio_api.infrastructure.waa.web_fallback import (
    WebPageFallbackSigner,
    handle_web_mock_rpc,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("gateway", [False, True])
async def test_concurrent_snapshots(gateway):
    barrier = asyncio.Barrier(2)
    tiers = {}

    async def request(method, payload, **kwargs):
        user = payload["authUser"]
        tiers[user] = payload["g1Tier"]
        await barrier.wait()
        return {"ok": True, "proof": f"proof-{user}", "headers": {"X-User": str(user)},
                    "poolState": ("cold", "hot")[user]}

    signer = WaaSigner(process=SimpleNamespace(request=request))
    session = GatewaySession()
    session._signer = signer

    async def sign(user):
        ctx = SessionContext(auth_user=str(user), cookies={"SAPISID": f"sap-{user}"},
                             tier=("Free", "Pro")[user], account_id=f"acc-{user}")
        if gateway:
            proof, headers = await session.generate_snapshot_with_headers([], ctx)
            state = ctx.pool_state
        else:
            result = await signer.generate_snapshot_with_context([], ctx.cookies, ctx.auth_user, ctx.tier)
            assert isinstance(result, WaaSigningResult)
            proof, headers, state = result.proof, result.headers, result.pool_state
        await barrier.wait()
        assert proof == f"proof-{user}"
        assert headers == signer.last_headers == {"X-User": str(user)}
        assert state == signer.last_pool_state == ("cold", "hot")[user]
        if gateway:
            assert session.get_signer_headers(ctx) == headers

    await asyncio.wait_for(asyncio.gather(sign(0), sign(1)), 3)
    assert tiers == {0: "", 1: "TIER1"}
    assert len(signer.snapshots) == 2
    assert not signer.last_headers


@pytest.mark.asyncio
async def test_http2_pool_retirement_and_cookie_merge(tmp_path, monkeypatch):
    store = account_store.AccountStore(accounts_dir=tmp_path)
    initial = {"SAPISID": "original", "SIDCC": "old", "__Secure-1PSIDTS": "old"}
    acc = store.save_account(name="test", email=None, cookie_id="r2", storage_state={
        "cookies": [{"name": k, "value": v} for k, v in initial.items()]
    })
    path = store.get_auth_path(acc.id)
    monkeypatch.setattr(account_store, "AccountStore", lambda: store)
    barrier = asyncio.Barrier(2)
    clients = []
    real_client = httpx.AsyncClient

    def create_client(**options):
        assert options["http2"] is True

        async def respond(request):
            assert "Accept-Encoding" not in request.headers
            if request.content == b"stream":
                return httpx.Response(200, content=b"ok")
            await barrier.wait()
            return httpx.Response(200, headers={"Set-Cookie": request.content.decode()})

        client = real_client(transport=httpx.MockTransport(respond))
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", create_client)
    transport = HTTPStreamTransport(proxy_url="http://proxy.test:8080")
    args = {"url": "https://example.test/rpc", "headers": {"Accept-Encoding": "gzip"}, "tier": "Free"}
    stream = transport.send_streaming_request(
        **args, body="stream", account_id=acc.id, revision="r1", cookies=initial.copy()
    )
    try:
        assert await anext(stream) == ("status", 200)
        old = clients[0]
        other = await transport._acquire("other", "r1")
        await transport._release(other)
        assert other.client is not old

        async def send(body):
            return await transport.send_request(
                **args, body=body, account_id=acc.id, revision="r2", auth_file=str(path),
                cookies=initial.copy(), expected_cookie_id="r2",
            )

        results = await asyncio.wait_for(asyncio.gather(
            send("SIDCC=fresh"), send("__Secure-1PSIDTS=rotated")
        ), 3)
        assert results == [(200, b"")] * 2
        assert len(clients) == 3
        assert not old.is_closed and not other.client.is_closed
        assert all(pool.client is not old for pool in transport._pools.values())
        assert [event async for event in stream] == [("chunk", b"ok")]
        assert old.is_closed
        assert cookie_parser.load_cookies_from_auth_file(path) == {
            **initial, "SIDCC": "fresh", "__Secure-1PSIDTS": "rotated",
        }
        changed = await transport._acquire(acc.id, "r2", "http://another.test:8080")
        await transport._release(changed)
        assert len(set(clients)) == 4
        assert changed.client is clients[3]
        await asyncio.sleep(0)
        assert clients[2].is_closed
    finally:
        await stream.aclose()
        await transport.close()


@pytest.mark.asyncio
async def test_web_fallback():
    async def run(account_key, digest, **kwargs):
        return WaaSigningResult("web", {"X-Web": "1"}, "cold", digest, account_key)

    runner = AsyncMock(side_effect=run)
    ipc = AsyncMock(return_value={"ok": False, "error": "SpiderMonkey VM failure"})
    signer = WaaSigner(process=SimpleNamespace(request=ipc),
                       web_fallback=WebPageFallbackSigner(runner))
    result = await signer.generate_snapshot_with_context([], {"SAPISID": "test"})
    ipc.assert_awaited_once()
    runner.assert_awaited_once()
    assert (result.mode, result.proof, result.headers) == ("web_fallback", "web", {"X-Web": "1"})


@pytest.mark.parametrize("method", ["SavePrompt", "CreatePrompt", "GenerateContent"])
def test_local_rpc(method):
    url = "https://example.test/$rpc/v1.MakerSuiteService/"
    status, headers, body = handle_web_mock_rpc(url + method, "private")
    assert status == 200 and headers["Content-Type"].startswith("application/json+protobuf")
    assert "private" not in body
    if method == "GenerateContent":
        assert json.loads(body) == [[[[[[""]], "model"], 1]]]
    else:
        assert json.loads(body) == [["prompts/local-mock"]]
    assert handle_web_mock_rpc(url + "Unknown") is None


@pytest.mark.asyncio
async def test_locked_model_skips_retry_and_cooldown(monkeypatch):
    record = Mock()
    monkeypatch.setattr(gemini, "_record_request_rotator_event", record)
    switch = AsyncMock(return_value=(False, None))
    monkeypatch.setattr(account_orchestrator, "_try_switch_account_with_context", switch)
    ctx = SessionContext(account_id="free", tier="Free")
    manager = gemini.Auth403RetryManager()
    manager.current_prepared = SimpleNamespace(ctx=ctx)
    client = Mock()
    with pytest.raises(HTTPException) as error:
        await manager.handle_403(ModelLockedError("locked"), model="test", client=client)
    assert error.value.status_code == 403 and error.value.detail["type"] == "model_locked"
    assert manager.count == 0 and not manager.force_recreate_signer
    assert manager.current_prepared is manager.pinned_ctx is None
    assert not client.mock_calls
    record.assert_not_called()


def test_wiz_and_logging_context():
    html = r'<script>window.WIZ_global_data={"WIu0Nc":123,"oPEP7c":"a\u0040b","QrtxK":"q","x":2}</script>'
    assert cookie_parser.parse_wiz_global_data(html) == {
        "WIu0Nc": "123", "oPEP7c": "a@b", "QrtxK": "q",
    }
    fields = [150, None, "ab", [True, 3]]
    for raw in (fields, [fields]):
        encoded = cookie_parser.encode_logging_context_bin(raw)
        assert base64.b64decode(encoded, validate=True) == bytes.fromhex("089601 1a026162 220408011003")
    assert cookie_parser.encode_logging_context_bin(None) == ""
