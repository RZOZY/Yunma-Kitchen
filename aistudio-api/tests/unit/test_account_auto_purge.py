"""Unit tests verifying non-destructive account lifecycle (zero auto-delete) and in-place re-import."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from aistudio_api.api import app as app_module
from aistudio_api.api.routes_accounts import (
    ProbeAndImportRequest,
    probe_and_import,
    reload_accounts,
)
from aistudio_api.api.state import runtime_state
from aistudio_api.application import api_service_gemini as gemini
from aistudio_api.application.account_orchestrator import purge_unusable_account
from aistudio_api.application.account_rotator import AccountRotator
from aistudio_api.application.account_service import AccountService
from aistudio_api.domain.errors import SessionExpiredError
from aistudio_api.infrastructure.account.account_store import AccountStore
from aistudio_api.infrastructure.gateway.session import GatewaySession, SessionContext


def _cookies_state(sid: str) -> dict[str, object]:
    return {
        "cookies": [
            {"name": "SID", "value": sid},
            {"name": "SAPISID", "value": f"sap-{sid}"},
            {"name": "OSID", "value": f"osid-{sid}"},
        ]
    }


def test_save_account_deduplicates_by_email_and_initializes_last_rotated_at(tmp_path):
    store = AccountStore(accounts_dir=tmp_path / "accounts")
    first = store.save_account(
        name="Google Account (u/0)",
        email="User@Example.com",
        storage_state=_cookies_state("sid-old"),
        auth_user="0",
        cookie_id="cookie_old",
        tier="Pro",
        group="vip",
        notes="keep-me",
    )
    assert first.last_rotated_at is not None and first.last_rotated_at > 0

    updated = store.save_account(
        name="Google Account (u/1)",
        email="user@example.com",
        storage_state=_cookies_state("sid-new"),
        auth_user="1",
        cookie_id="cookie_new",
        tier="Free",
    )

    assert updated.id == first.id
    assert updated.auth_user == "1"
    assert updated.cookie_id == "cookie_new"
    assert updated.tier == "Pro"
    assert updated.group == "vip"
    assert updated.notes == "keep-me"
    assert len(store.list_accounts()) == 1


@pytest.mark.asyncio
async def test_purge_unusable_account_is_strictly_non_destructive(tmp_path):
    store = AccountStore(accounts_dir=tmp_path / "accounts")
    service = AccountService(store)
    acc = service.save_account_from_cookies(
        name="Retained",
        email="keep@example.test",
        storage_state=_cookies_state("sid-keep"),
        cookie_id="cookie_keep",
    )
    rotator = AccountRotator(store)

    purged = await purge_unusable_account(
        acc.id,
        reason="session_expired",
        expected_cookie_id="cookie_keep",
        account_service=service,
        rotator=rotator,
        client=None,
    )
    assert purged is False
    assert service.get_account(acc.id) is not None
    assert (tmp_path / "accounts" / acc.id / "auth.json").is_file()


@pytest.mark.asyncio
async def test_runtime_session_expired_marks_login_required_and_switches_without_deleting(
    tmp_path, monkeypatch
):
    store = AccountStore(accounts_dir=tmp_path / "accounts")
    service = AccountService(store)
    dead = service.save_account_from_cookies(
        name="Dead",
        email="dead@example.test",
        storage_state=_cookies_state("sid-dead"),
        cookie_id="c_dead",
    )
    backup = service.save_account_from_cookies(
        name="Backup",
        email="backup@example.test",
        storage_state=_cookies_state("sid-ok"),
        cookie_id="c_ok",
    )
    rotator = AccountRotator(store)
    session = GatewaySession()
    await service.activate_account(dead.id, session)
    client = SimpleNamespace(session=session)
    ctx = SessionContext(
        auth_file=str(service.get_account_auth_path(dead.id)),
        auth_user="0",
        cookies={"SID": "sid-dead"},
        cookie_id="c_dead",
    )

    orig_svc = runtime_state.account_service
    orig_rot = runtime_state.rotator
    orig_cli = runtime_state.client
    try:
        monkeypatch.setattr(runtime_state, "account_service", service)
        monkeypatch.setattr(runtime_state, "rotator", rotator)
        monkeypatch.setattr(runtime_state, "client", client)
        monkeypatch.setattr(
            service,
            "rotate_account_cookies",
            AsyncMock(return_value={"ok": False, "status": 401, "updated": []}),
        )
        monkeypatch.setattr(gemini, "MAX_RETRIES", 1)

        with pytest.raises(HTTPException) as err:
            await gemini.handle_attempt_exception(
                SessionExpiredError("expired"),
                attempt=0,
                model_path="gemini-3.8-flash",
                normalized_model="models/gemini-3.8-flash",
                request_ctx=ctx,
            )

        assert err.value.status_code == 401
        # Account MUST NOT be deleted from disk or registry!
        assert service.get_account(dead.id) is not None
        assert rotator.get_account_stats(dead.id).session_expired is True
        assert service.get_account(backup.id) is not None
        assert service.get_active_account().id == backup.id
    finally:
        runtime_state.account_service = orig_svc
        runtime_state.rotator = orig_rot
        runtime_state.client = orig_cli


@pytest.mark.asyncio
async def test_probe_and_import_preserves_other_accounts_and_revives_expired_account(
    tmp_path, monkeypatch
):
    store = AccountStore(accounts_dir=tmp_path / "accounts")
    service = AccountService(store)
    old_expired = service.save_account_from_cookies(
        name="OldExpired",
        email="revive@example.test",
        storage_state=_cookies_state("sid-old"),
        auth_user="0",
        cookie_id="c_old",
    )
    rotator = AccountRotator(store)
    rotator.record_session_expired(old_expired.id)
    assert rotator.get_account_stats(old_expired.id).session_expired is True
    runtime = SimpleNamespace(client=SimpleNamespace(session=None), rotator=rotator)

    monkeypatch.setattr(
        "aistudio_api.infrastructure.account.cookie_parser.probe_google_accounts_infinite",
        AsyncMock(
            return_value=[
                {
                    "auth_user": "0",
                    "email": "fresh@example.test",
                    "tier": "Pro",
                }
            ]
        ),
    )

    resp = await probe_and_import(
        ProbeAndImportRequest(cookies="SID=sid-fresh; SAPISID=sap-fresh; OSID=osid-fresh"),
        account_service=service,
        runtime_state=runtime,
    )
    assert resp.imported_count == 1
    # Existing expired account is retained (NOT deleted!) until admin explicitly deletes or re-logins
    assert service.get_account(old_expired.id) is not None
    assert {a.email for a in service.list_accounts()} == {"revive@example.test", "fresh@example.test"}

    # Re-importing fresh cookies for revive@example.test updates in-place and clears session_expired!
    monkeypatch.setattr(
        "aistudio_api.infrastructure.account.cookie_parser.verify_makersuite_auth",
        AsyncMock(return_value=(True, 200, "ok")),
    )
    monkeypatch.setattr(
        "aistudio_api.infrastructure.account.cookie_parser.probe_account_benefit_tier",
        AsyncMock(return_value="Ultra"),
    )
    resp_revive = await probe_and_import(
        ProbeAndImportRequest(
            cookies='{"SAPISID":"sap-revived","SID":"sid-revived","OSID":"osid-revived"}',
            auth_user="0",
            email="revive@example.test",
        ),
        account_service=service,
        runtime_state=runtime,
    )
    assert resp_revive.imported_count == 1
    assert resp_revive.accounts[0].id == old_expired.id
    assert resp_revive.accounts[0].tier == "Ultra"
    assert rotator.get_account_stats(old_expired.id).session_expired is False

    reload_res = await reload_accounts(account_service=service, runtime_state=runtime)
    assert reload_res["ok"] is True and reload_res["account_count"] == 2


@pytest.mark.asyncio
async def test_background_rotation_401_marks_expired_only_on_rpc_401_and_never_deletes(
    tmp_path, monkeypatch
):
    from aistudio_api.application import account_rotator, account_service
    from aistudio_api.infrastructure.account import account_store, cookie_parser
    from aistudio_api.infrastructure.waa import daemon

    store = AccountStore(accounts_dir=tmp_path / "accounts")
    service = AccountService(store)
    acc = service.save_account_from_cookies(
        name="DeadBG",
        email="deadbg@example.test",
        storage_state=_cookies_state("sid-deadbg"),
        cookie_id="c_bg",
    )
    # Force rotation due immediately
    store._registry.accounts[acc.id].last_rotated_at = 1.0
    store._save_registry(store._registry)

    rotator = AccountRotator(store)
    session = GatewaySession()
    client = SimpleNamespace(session=session, switch_auth=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(
        service,
        "rotate_account_cookies",
        AsyncMock(return_value={"ok": False, "status": 401, "cookies": _cookies_state("sid-deadbg")}),
    )
    cycle_finished = asyncio.Event()
    stay_idle = asyncio.Event()
    tasks: list[asyncio.Task[object]] = []
    original_create_task = asyncio.create_task

    async def controlled_sleep(delay):
        if delay == 5.0:
            return
        cycle_finished.set()
        await stay_idle.wait()

    def capture_task(coro):
        t = original_create_task(coro)
        tasks.append(t)
        return t

    monkeypatch.setattr(daemon, "ensure_signer_ready", AsyncMock())
    monkeypatch.setattr(daemon, "stop_signer_daemon", AsyncMock())
    monkeypatch.setattr(account_store, "AccountStore", lambda: store)
    monkeypatch.setattr(account_service, "AccountService", lambda _s: service)
    monkeypatch.setattr(account_rotator, "init_rotator", lambda _s: rotator)
    monkeypatch.setattr(app_module, "AIStudioClient", lambda: client)
    monkeypatch.setattr(
        cookie_parser,
        "verify_makersuite_auth",
        AsyncMock(return_value=(False, 401, "unauthenticated")),
    )
    monkeypatch.setattr(
        app_module,
        "asyncio",
        SimpleNamespace(
            sleep=controlled_sleep,
            create_task=capture_task,
            Semaphore=asyncio.Semaphore,
            gather=asyncio.gather,
            CancelledError=asyncio.CancelledError,
        ),
    )

    try:
        async with app_module.lifespan(app_module.app):
            await asyncio.wait_for(cycle_finished.wait(), timeout=2.0)
            # Account is RETAINED on disk & registry, only marked session_expired!
            assert service.get_account(acc.id) is not None
            assert rotator.get_account_stats(acc.id).session_expired is True
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
