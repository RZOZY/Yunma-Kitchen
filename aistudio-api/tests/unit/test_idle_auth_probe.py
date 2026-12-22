from unittest.mock import AsyncMock, Mock

import pytest

from aistudio_api.api.app import run_idle_auth_probe_once
from aistudio_api.application import account_rotator
from aistudio_api.infrastructure.account import account_store, cookie_parser


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(account_rotator.settings, "persist_rotator", False)
    monkeypatch.setattr(account_rotator.time, "time", lambda: 10000.0)
    monkeypatch.setattr(account_store, "is_primary_write_allowed", lambda: True)
    acc = account_store.AccountMeta("a", "test", None, "", auth_user="2", cookie_id="v1")
    store = Mock(spec=account_store.AccountStore)
    store.list_accounts.return_value = [acc]
    store.get_account.return_value = acc
    store.is_cookie_generation_current.return_value = True
    rotator = account_rotator.AccountRotator(store)
    stats = rotator.get_account_stats("a")
    stats.last_auth_verified_at = 6400.0
    verify = AsyncMock(return_value=(True, 200, "ok"))
    monkeypatch.setattr(cookie_parser, "verify_makersuite_auth", verify)
    monkeypatch.setattr(cookie_parser, "load_cookies_from_auth_file", lambda _: {"test": "1"})
    return store, rotator, stats, verify


async def test_standby(probe, monkeypatch):
    store, rotator, stats, verify = probe
    monkeypatch.setattr(account_store, "is_primary_write_allowed", lambda: False)
    await run_idle_auth_probe_once(store, rotator)
    verify.assert_not_awaited()
    rotator.mark_auth_verified("a")
    rotator.record_session_expired("a")
    assert not stats.session_expired and stats.last_auth_verified_at == 6400


@pytest.mark.parametrize("state", ["disabled", "expired", "verification", "restricted", "cooldown"])
async def test_skip_unhealthy(probe, state):
    store, rotator, stats, verify = probe
    if state == "disabled":
        store.get_account("a").enabled = False
    elif state == "expired":
        stats.session_expired = True
    elif state == "verification":
        stats.verification_required = True
    elif state == "restricted":
        stats.restricted_until = 11000
    else:
        stats.get_model_daily("gemini-3.1-pro-preview").cooldown_until = 11000
    await run_idle_auth_probe_once(store, rotator)
    verify.assert_not_awaited()


@pytest.mark.parametrize("field", ["last_success_ts", "last_auth_verified_at"])
async def test_recent_activity(probe, field):
    store, rotator, stats, verify = probe
    setattr(stats, field, 6401)
    await run_idle_auth_probe_once(store, rotator)
    verify.assert_not_awaited()


async def test_exact_hour(probe):
    store, rotator, stats, verify = probe
    await run_idle_auth_probe_once(store, rotator)
    verify.assert_awaited_once()
    assert verify.await_args.kwargs["auth_user"] == "2"
    assert stats.last_auth_verified_at == 10000
    assert stats.last_success_ts == 0


@pytest.mark.parametrize("code", [401, 403])
async def test_expired(probe, code):
    store, rotator, stats, verify = probe
    verify.return_value = False, code, "unauthenticated"
    await run_idle_auth_probe_once(store, rotator)
    assert stats.session_expired
    assert stats.session_expired_reason == "闲置静默真验权发现登录态已失效"
    assert stats.last_auth_verified_at == 6400


@pytest.mark.parametrize("case", ["timeout", "exception", "reimport", "demotion"])
async def test_discard_result(probe, case, monkeypatch):
    store, rotator, stats, verify = probe

    async def respond(*args, **kwargs):
        if case == "timeout":
            return True, 0, "network_inconclusive:timeout"
        if case == "exception":
            raise TimeoutError
        if case == "reimport":
            store.is_cookie_generation_current.return_value = False
        else:
            monkeypatch.setattr(account_store, "is_primary_write_allowed", lambda: False)
        return False, 401, "unauthenticated"

    verify.side_effect = respond
    await run_idle_auth_probe_once(store, rotator)
    verify.assert_awaited_once()
    assert not stats.session_expired and stats.last_auth_verified_at == 6400
