"""Tests for per-model quota-balanced account scheduling across Pro & Ultra accounts."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

_AISTUDIO_SRC = Path(__file__).resolve().parents[3] / "aistudio-api" / "src"
if str(_AISTUDIO_SRC) not in sys.path:
    sys.path.insert(0, str(_AISTUDIO_SRC))

from aistudio_api.application.account_rotator import AccountRotator  # noqa: E402
from aistudio_api.infrastructure.gateway.model_defaults import (  # noqa: E402
    invalidate_config_cache,
)


@dataclass
class _FakeAccount:
    id: str
    name: str
    email: str
    tier: str
    enabled: bool = True
    auth_user: str = "0"
    group: str = "default"
    notes: str = ""


class _FakeAccountStore:
    def __init__(self, accounts: list[_FakeAccount]) -> None:
        self._accounts = accounts

    def list_accounts(self) -> list[_FakeAccount]:
        return list(self._accounts)

    def get_account(self, account_id: str) -> _FakeAccount | None:
        return next((a for a in self._accounts if a.id == account_id), None)


NEON = "gemini-4-neon"
HELIUM = "gemini-helium"
CARBON = "gemini-4-carbon"


def _waterfilling_rotator(monkeypatch, tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("rotator:\n  strategy: waterfilling_2d\n", encoding="utf-8")
    monkeypatch.setenv("AISTUDIO_CONFIG_FILE", str(config))
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "rotator_state.json"))
    monkeypatch.setenv("AISTUDIO_MIN_LAUNCH_INTERVAL_SEC", "0")
    invalidate_config_cache()
    store = _FakeAccountStore([
        _FakeAccount("acc_pro", "Pro-1", "pro@example.com", "Pro"),
        _FakeAccount("acc_ultra", "Ultra-1", "ultra@example.com", "Ultra"),
    ])
    return AccountRotator(store)  # type: ignore[arg-type]


def test_waterfilling_selects_higher_neon_level_and_isolates_helium(monkeypatch, tmp_path):
    rotator = _waterfilling_rotator(monkeypatch, tmp_path)
    matrix = rotator.get_quota_matrix()
    assert matrix["strategy"] == "waterfilling_2d"
    models = {row["account_id"]: row["models"] for row in matrix["accounts"]}
    pro, ultra = models["acc_pro"], models["acc_ultra"]
    assert not pro[CARBON]["supported"] and pro[CARBON]["required_tier"] == "Ultra"
    assert ultra[CARBON]["supported"]
    assert (pro[NEON]["limit"], ultra[NEON]["limit"]) == (50, 100)
    assert (pro[HELIUM]["limit"], ultra[HELIUM]["limit"]) == (100, 150)
    assert ultra[NEON]["water_level_h"] > pro[NEON]["water_level_h"]

    chosen = asyncio.run(rotator.get_next_account(model=NEON))
    assert chosen.id == "acc_ultra"
    rotator.record_success(chosen.id, model=NEON)
    rotator.record_rate_limited(chosen.id, model=NEON, message="daily quota exhausted")
    assert asyncio.run(rotator.get_next_account(model=NEON)).id == "acc_pro"
    assert rotator.is_account_available(chosen.id, model=HELIUM)
    assert asyncio.run(rotator.get_next_account(model=HELIUM)).id == chosen.id
    row = next(r for r in rotator.get_quota_matrix()["accounts"] if r["account_id"] == chosen.id)
    assert row["models"][NEON]["used"] == 1
    assert not row["models"][NEON]["available"]
    assert row["models"][HELIUM]["available"]


def test_waterfilling_rebalances_neon_as_ultra_is_consumed(monkeypatch, tmp_path):
    rotator = _waterfilling_rotator(monkeypatch, tmp_path)
    counts = {"acc_pro": 0, "acc_ultra": 0}
    for _ in range(70):
        chosen = asyncio.run(rotator.get_next_account(model=NEON))
        counts[chosen.id] += 1
        rotator.record_success(chosen.id, model=NEON)
    # Starting with 50 and 100 requests, both accounts should have similar headroom now.
    assert counts["acc_ultra"] > counts["acc_pro"] > 0
    levels = [row["models"][NEON]["water_level_h"] for row in rotator.get_quota_matrix()["accounts"]]
    assert abs(levels[0] - levels[1]) <= 1
    assert asyncio.run(rotator.get_next_account(model=CARBON)).id == "acc_ultra"


def test_waterfilling_concurrency_slot_401_guard_and_hot_reload(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    import json
    import time
    from unittest.mock import AsyncMock, MagicMock

    from aistudio_api.infrastructure.gateway import egress_gate  # noqa: F401
    from aistudio_api.api import routes_accounts
    from aistudio_api.api.state import runtime_state
    from aistudio_api.application import account_orchestrator, api_service_gemini as gemini
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.application.account_service import AccountService
    from aistudio_api.domain.errors import AuthError, SessionExpiredError
    from aistudio_api.infrastructure.account import cookie_parser
    from aistudio_api.infrastructure.account.account_store import AccountStore
    from aistudio_api.infrastructure.gateway.client import AIStudioClient, PreparedRequest
    from aistudio_api.infrastructure.gateway.session import GatewaySession
    from aistudio_api.infrastructure.waa import daemon as waa_daemon

    monkeypatch.setenv("AISTUDIO_MIN_LAUNCH_INTERVAL_SEC", "0")
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "egg_data"))
    gate = tmp_path / "egg_data" / "mihomo" / "egress_gate.json"
    gate.parent.mkdir(parents=True, exist_ok=True)
    gate.write_text(json.dumps({"blocked": False, "config_blocked": False, "updated_at": time.time()}), encoding="utf-8")
    monkeypatch.setenv("AISTUDIO_DATA_DIR", str(tmp_path / "aistudio_data"))
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "rotator_v105.json"))
    acc_dir = tmp_path / "accounts_v105"
    astore = AccountStore(accounts_dir=acc_dir)
    svc = AccountService(astore)

    ultra = svc.save_account_from_cookies(
        account_id="acc_2000ultra",
        name="Ultra Main",
        email="ultra@example.test",
        storage_state={"cookies": [{"name": "SAPISID", "value": "sap_ultra"}, {"name": "SID", "value": "sid_ultra"}]},
        cookie_id="cid_u1",
        tier="Ultra",
    )
    pro1 = svc.save_account_from_cookies(
        account_id="acc_9001pro",
        name="Pro 1",
        email="pro1@example.test",
        storage_state={"cookies": [{"name": "SAPISID", "value": "sap_pro1"}, {"name": "SID", "value": "sid_pro1"}]},
        cookie_id="cid_p1",
        tier="Pro",
    )
    pro2 = svc.save_account_from_cookies(
        account_id="acc_9002pro",
        name="Pro 2",
        email="pro2@example.test",
        storage_state={"cookies": [{"name": "SAPISID", "value": "sap_pro2"}, {"name": "SID", "value": "sid_pro2"}]},
        cookie_id="cid_p2",
        tier="Pro",
    )
    rotator = AccountRotator(astore)
    session = GatewaySession()
    client = MagicMock(spec=AIStudioClient)
    client.session = session

    from aistudio_api.infrastructure.gateway import model_defaults

    model_defaults.invalidate_config_cache()
    monkeypatch.setattr(runtime_state, "account_service", svc)
    monkeypatch.setattr(runtime_state, "rotator", rotator)
    monkeypatch.setattr(runtime_state, "client", client)
    monkeypatch.setattr(
        model_defaults,
        "get_configured_rotator_settings",
        lambda: {
            "strategy": "waterfilling_2d",
            "cooldowns": {"rate_limited_short": 60, "rate_limited_drip": 300, "rate_limited_drip_extended": 600},
        },
    )

    async def _scenario() -> None:
        await svc.activate_account(ultra.id, session)

        # Carbon is Ultra-only. Neon can also use the higher Ultra water level.
        c_carbon = await rotator.get_next_account(model="gemini-4-carbon")
        assert c_carbon is not None and c_carbon.id == ultra.id

        c_neon_1 = await rotator.get_next_account(model="gemini-4-neon")
        assert c_neon_1 is not None and c_neon_1.id == ultra.id
        rotator.record_restricted(ultra.id, reason="verify", hours=1.0)
        c_neon_2 = await rotator.get_next_account(model="gemini-4-neon")
        assert c_neon_2 is not None and c_neon_2.id in {pro1.id, pro2.id}
        rotator.clear_cooldown(ultra.id)

        rotator.record_restricted(pro1.id, reason="verify", hours=1.0)
        rotator.record_restricted(pro2.id, reason="verify", hours=1.0)
        chosen = await rotator.get_next_account(model="gemini-4-neon")
        assert chosen is not None and chosen.id == ultra.id

        # clear_cooldown clears restricted_until too!
        rotator.clear_cooldown(pro1.id)
        rotator.clear_cooldown(pro2.id)
        assert rotator.is_account_available(pro1.id, "gemini-4-neon") is True

        # 2. Isolated SessionContext survives concurrent switch / _clear_gateway_context, and _is_prepared_binding_current stays valid
        ultra_ctx = await account_orchestrator.ensure_active_account(0, model="gemini-4-carbon")
        assert ultra_ctx is not None and ultra_ctx.cookies.get("SAPISID") == "sap_ultra"
        prep_ultra = PreparedRequest(
            url="https://example.test/rpc", headers={}, body="[]", model="models/gemini-4-carbon", ctx=ultra_ctx
        )
        await svc.activate_account(pro1.id, session)
        assert gemini._is_prepared_binding_current(prep_ultra) is True
        account_orchestrator._clear_gateway_context()
        assert ultra_ctx.cookies.get("SAPISID") == "sap_ultra"

        # Default per-account generation slots.
        active_now = 0
        peak_seen = 0

        async def _worker() -> None:
            nonlocal active_now, peak_seen
            async with account_orchestrator.acquire_account_generation_slot(pro1.id):
                active_now += 1
                peak_seen = max(peak_seen, active_now)
                await asyncio.sleep(0.02)
                active_now -= 1

        await asyncio.gather(*(_worker() for _ in range(5)))
        assert peak_seen == 3
        assert rotator.get_in_flight(pro1.id) == 0

        # 4. 401 secondary disk verification refuses to mark healthy Ultra account session_expired!
        monkeypatch.setattr(
            cookie_parser,
            "verify_makersuite_auth",
            AsyncMock(return_value=(True, 200, "")),
        )
        monkeypatch.setattr(
            svc,
            "rotate_account_cookies",
            AsyncMock(return_value={"ok": False, "status": 0}),
        )
        retried = await gemini.handle_attempt_exception(
            SessionExpiredError("HTTP 401: transient missing credential"),
            attempt=0,
            model_path="gemini-4-carbon",
            normalized_model="models/gemini-4-carbon",
            request_ctx=ultra_ctx,
            has_yielded_data=False,
        )
        assert retried is True
        u_st = rotator.get_account_stats(ultra.id)
        assert u_st is not None and u_st.session_expired is False

        # 5. Level 3 retries once with a fresh signer, then expires the failed account.
        pro2_ctx = await account_orchestrator.ensure_active_account(0, model="gemini-helium")
        assert pro2_ctx is not None
        _, target_403_id = gemini._request_account(pro2_ctx)
        assert target_403_id in {pro1.id, pro2.id, ultra.id}
        mgr = gemini.Auth403RetryManager()
        err_403 = AuthError("HTTP 403: The caller does not have permission")
        options = dict(model="gemini-helium", client=client, request_ctx=pro2_ctx)
        assert await mgr.handle_403(err_403, **options) is True
        assert mgr.force_recreate_signer and mgr.pinned_ctx is pro2_ctx
        assert not rotator.get_account_stats(target_403_id).session_expired
        assert await mgr.handle_403(err_403, **options) is True
        assert not mgr.force_recreate_signer
        assert rotator.get_account_stats(target_403_id).session_expired
        assert svc.get_active_account().id != target_403_id
        assert not rotator.is_account_available(target_403_id, "gemini-helium")
        rotator.clear_cooldown(target_403_id, clear_auth_flags=True)
        assert rotator.is_account_available(target_403_id, "gemini-helium") is True

        # 6. reload_accounts revives stale session_expired account & prunes orphan waa_workers
        rotator.record_session_expired(pro1.id)
        assert rotator.get_account_stats(pro1.id).session_expired is True  # type: ignore[union-attr]

        fake_data_dir = tmp_path / "aistudio_data"
        workers_dir = fake_data_dir / "waa_workers"
        keep_hash = hashlib.sha256(b"sap_ultra").hexdigest()[:12]
        (workers_dir / f"acc_{keep_hash}_u0").mkdir(parents=True)
        (workers_dir / "acc_deadbeef0000_u0").mkdir(parents=True)
        monkeypatch.setattr("aistudio_api.config.resolve_data_dir", lambda: fake_data_dir)
        monkeypatch.setattr(
            "aistudio_api.infrastructure.account.account_store.AccountStore",
            lambda *a, **kw: astore,
        )

        reload_res = await routes_accounts.reload_accounts(account_service=svc, runtime_state=runtime_state)
        assert pro1.id in (reload_res.get("revived_account_ids") or [])
        assert rotator.get_account_stats(pro1.id).session_expired is False  # type: ignore[union-attr]
        assert (workers_dir / f"acc_{keep_hash}_u0").is_dir()
        assert not (workers_dir / "acc_deadbeef0000_u0").exists()
        assert waa_daemon.prune_orphan_waa_workers() == 0

    asyncio.run(_scenario())
