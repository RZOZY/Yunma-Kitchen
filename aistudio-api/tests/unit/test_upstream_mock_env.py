import pytest

from aistudio_api.infrastructure.gateway import session
from aistudio_api.infrastructure.waa import daemon, signer


def test_rpc_urls(monkeypatch):
    monkeypatch.delenv("AISTUDIO_RPC_BASE_URL", raising=False)
    monkeypatch.delenv("AISTUDIO_UPSTREAM_BASE_URL", raising=False)
    service = "/$rpc/google.internal.alkali.applications.makersuite.v1.MakerSuiteService"
    assert session.get_generate_content_url() == "https://alkalimakersuite-pa.clients6.google.com" + service + "/GenerateContent"
    monkeypatch.setenv("AISTUDIO_UPSTREAM_BASE_URL", "http://localhost/")
    assert session.get_count_tokens_url() == "http://localhost" + service + "/CountTokens"
    monkeypatch.setenv("AISTUDIO_RPC_BASE_URL", "http://localhost/$rpc/test/")
    assert session.get_create_decision_url() == "http://localhost/$rpc/test/CreateDecision"
    assert session.get_makersuite_rpc_url("/ListModels") == "http://localhost/$rpc/test/ListModels"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
async def test_mock_signer(monkeypatch, value):
    key = "AISTUDIO_DISABLE_WAA_SIGNER_FOR_MOCK_UPSTREAM"
    monkeypatch.delenv(key, raising=False)
    assert not daemon.mock_upstream_signer_disabled()
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(daemon, "signer_binary_path", lambda: pytest.fail("binary lookup"))
    await daemon.ensure_signer_ready()
    result = await signer.WaaSigner().generate_snapshot_with_context([], {})
    assert result.proof == "mock-waa-proof"
    assert result.headers == {"x-goog-mock-waa": "1"}
    assert result.mode == result.pool_state == "mock"
    assert result.digest == signer.extract_content_digest([])[1]
    assert result.account_key == daemon.account_worker_key({}, "0")
