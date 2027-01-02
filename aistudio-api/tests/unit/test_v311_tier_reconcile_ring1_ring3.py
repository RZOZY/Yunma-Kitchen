"""V3.1.1 benefit evidence, generation-safe persistence and periodic reconciliation."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest

from aistudio_api.api import app, routes_accounts
from aistudio_api.application import account_rotator
from aistudio_api.application.account_import import (
    save_imported_account,
    save_probed_accounts,
)
from aistudio_api.application.account_service import AccountService
from aistudio_api.application.tier_reconcile import TierProbe
from aistudio_api.infrastructure.account import account_store, cookie_parser
from aistudio_api.infrastructure.account.cookie_parser import (
    BenefitProbeResult,
    parse_benefit_tier_response,
    probe_account_benefit_strict,
    probe_account_benefit_tier,
    verify_makersuite_auth,
)
from aistudio_api.infrastructure.gateway import egress_gate

COOKIES = {"SAPISID": "fixture-secret"}
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(account_rotator.settings, "persist_rotator", False)
    monkeypatch.setattr(egress_gate, "egress_blocked", lambda: False)
    monkeypatch.setattr(app, "egress_blocked", lambda: False)


@pytest.fixture
def store(tmp_path):
    return account_store.AccountStore(tmp_path / "accounts")


def save(
    store,
    aid="a",
    tier="Free",
    *,
    cookie_id="first",
    user="0",
    stamp=None,
    enabled=True,
):
    return store.save_account(
        name=aid,
        email=f"{aid}@example.invalid",
        account_id=aid,
        tier=tier,
        storage_state={"cookies": [{"name": "SAPISID", "value": aid}]},
        cookie_id=cookie_id,
        auth_user=user,
        tier_checked_at=stamp,
        enabled=enabled,
    )


def persisted(store, aid="a"):
    meta = json.loads((store._accounts_dir / aid / "meta.json").read_bytes())
    entry = json.loads(store._registry_path.read_bytes())["accounts"][aid]
    assert entry == meta
    return entry["tier"], entry["tier_checked_at"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("[0]", "Free"),
        (")]}'\n[1]", "Pro"),
        ("[2,null]", "Ultra"),
        ("[3]", "Plus"),
        ("", None),
        ("<html>", None),
        ("[]", None),
        ("[null]", None),
        ("[,2]", None),
        ("[true]", None),
        ("[false]", None),
        ('["0"]', None),
        ("[0.5]", None),
        ("[4]", None),
        ("[-1]", None),
        ("[0]garbage", None),
        ("0", None),
    ],
)
async def test_strict_enum_and_legacy_auth(body, expected):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    async with httpx.AsyncClient(transport=transport) as client:
        result = await probe_account_benefit_strict(COOKIES, client=client)
        assert result == BenefitProbeResult(True, 200, "ok", expected)
        assert await verify_makersuite_auth(COOKIES, client=client) == (True, 200, "ok")
        assert (
            await probe_account_benefit_tier(COOKIES, client=client, default=None)
            == expected
        )
    assert parse_benefit_tier_response("garbage") == "Free"
    assert parse_benefit_tier_response([2]) == "Ultra"


@pytest.mark.parametrize(
    ("code", "body", "alive"),
    [
        (201, "[0]", True),
        (401, "[2]", False),
        (403, "LOGIN_REQUIRED", False),
        (403, "[0]", True),
        (503, "egress_blocked", True),
        (500, "[1]", True),
        (0, "", True),
    ],
)
async def test_inconclusive_or_rejected_auth_never_confirms(code, body, alive):
    def reply(request):
        if not code:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(code, text=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        result = await probe_account_benefit_strict(COOKIES, client=client)
    assert (result.alive, result.status_code, result.confirmed_tier) == (
        alive,
        code,
        None,
    )


async def test_local_egress_block_is_not_expiration(monkeypatch):
    monkeypatch.setattr(egress_gate, "egress_blocked", lambda: True)
    assert await probe_account_benefit_strict(COOKIES) == BenefitProbeResult(
        True, 503, "egress_blocked"
    )
    with pytest.raises(egress_gate.EgressBlocked):
        await verify_makersuite_auth(COOKIES)
    assert (await probe_account_benefit_strict({})).confirmed_tier is None


def test_non_reentrant_cold_load_writeback_and_callback(store):
    acc = save(store, tier="Pro")
    store._registry = None
    outcomes = []

    def record(aid, old, new, *, checked_at):
        # Calling get_account from a hook must not re-enter a held lock.
        outcomes.append((aid, old, new, checked_at, store.get_account(aid).tier))

    def reconcile():
        TierProbe(acc.id, "first", "0", 10).apply(
            store,
            SimpleNamespace(record_tier_reconcile=record),
            "Free",
        )

    worker = threading.Thread(target=reconcile, daemon=True)
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive(), "non-reentrant store lock deadlocked"
    assert outcomes == [("a", "Pro", "Free", 10, "Free")]
    assert persisted(store) == ("Free", 10)


def test_generation_timestamp_and_unknown_guards(store):
    save(store, tier="Pro", cookie_id="v2", user="2", stamp=100)
    for cookie, user, stamp, tier in [
        ("first", "2", 101, "Free"),
        ("v2", "1", 101, "Free"),
        ("v2", "2", 99, "Ultra"),
        ("v2", "2", 101, None),
        ("v2", "2", 101, "unknown"),
        ("v2", "2", float("nan"), "Free"),
    ]:
        assert not store.reconcile_account_tier(
            "a",
            tier,
            expected_cookie_id=cookie,
            expected_auth_user=user,
            checked_at=stamp,
        )
    assert not store.reconcile_account_tier("missing", "Pro")
    assert persisted(store) == ("Pro", 100)
    assert store.get_account("a").tier == "Pro"


def test_same_tier_refresh_and_ultra_variant(store):
    save(store, tier="Ultra_20X")
    rotator = account_rotator.AccountRotator(store)
    assert TierProbe("a", "first", "0", 101).apply(store, rotator, "Ultra")
    assert persisted(store) == ("Ultra_20X", 101)
    assert rotator.state_version == 0
    assert rotator.healing_summary()["reconciled_count"] == 1
    assert store.reconcile_account_tier("a", "Free", checked_at=102)
    assert persisted(store) == ("Free", 102)


def test_save_and_cold_reload_keep_confirmed_free(store):
    save(store, tier="Pro", stamp=100)
    save(store, cookie_id="v2")
    assert persisted(store) == ("Pro", 100)
    save(store, tier="Free", stamp=105)
    assert persisted(store) == ("Free", 105)
    save(store, tier="Ultra", stamp=104)
    save(store, tier="Pro")
    save(store)
    assert persisted(store) == ("Free", 105)
    account_store.AccountStore._instances.pop(store._accounts_dir)
    cold = account_store.AccountStore(store._accounts_dir)
    assert cold.get_account("a").tier == "Free"
    assert cold.get_account("a").tier_checked_at == 105


@pytest.mark.parametrize("hint", ["Pro", "TIER1"])
def test_unconfirmed_hint_keeps_confirmed_ultra_on_reimport(store, hint):
    save(store, tier="Ultra", stamp=105)
    result = save(store, tier=hint, cookie_id="replacement")
    assert result.cookie_id == "replacement"
    assert (result.tier, result.tier_checked_at) == persisted(store) == ("Ultra", 105)


@pytest.mark.parametrize("account_id", ["a", None])
def test_stale_import_rejects_entire_credential(store, monkeypatch, account_id):
    acc = save(store, tier="Pro", cookie_id="new", user="2", stamp=105)
    before = acc.to_dict()
    write = Mock(wraps=account_store._atomic_write_json)
    notify = Mock()
    monkeypatch.setattr(account_store, "_atomic_write_json", write)
    result = store.save_account(
        name="stale", email=acc.email, account_id=account_id,
        storage_state={"cookies": [{"name": "SAPISID", "value": "old"}]},
        cookie_id="old", auth_user="1", tier="Free", tier_checked_at=104,
        on_tier_reconcile=notify,
    )
    write.assert_not_called()
    notify.assert_not_called()
    assert result is store.get_account("a") is acc
    assert acc.to_dict() == before


def test_rejected_import_keeps_newer_generation_rotator_state(store, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    acc = save(store, tier="Pro", cookie_id="new", stamp=105)
    rotator = account_rotator.AccountRotator(store)
    stats = rotator.get_account_stats(acc.id)
    stats.session_expired = True
    stats.next_launch_ts = NOW + 30
    daily = stats.get_model_daily("model")
    daily.cooldown_until = NOW + 60
    daily.model_locked_until = NOW + 120

    result = save_imported_account(
        AccountService(store), rotator, name="stale", email=acc.email,
        storage_state={"cookies": []}, auth_user="0", cookie_id="old",
        tier="Free", checked_at=104,
    )
    assert result.cookie_id == "new"
    stats = rotator.get_account_stats(acc.id)
    assert stats.session_expired
    assert stats.next_launch_ts == NOW + 30
    daily = stats.get_model_daily("model")
    assert daily.cooldown_until == NOW + 60
    assert daily.model_locked_until == NOW + 120


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["auth.json", "meta.json", "registry.json"])
def test_import_write_failure_restores_files_and_registry(store, monkeypatch, existing, failure):
    acc = save(store, tier="Pro", stamp=100) if existing else None
    registry = store._load_registry()
    before = registry.to_dict()
    directory = store._accounts_dir / "a"
    paths = (directory / "auth.json", directory / "meta.json", store._registry_path)
    if existing:
        for path in paths[:2]:
            path.write_bytes(path.read_bytes() + b"\r\n  ")

    def snapshot():
        return {p: p.read_bytes() for p in paths if p.exists()}

    files = snapshot()
    write = account_store._atomic_write_json
    notify = Mock()

    def fail(path, data):
        if path.name == failure:
            assert registry.to_dict() == before
            raise OSError("disk full")
        write(path, data)

    monkeypatch.setattr(account_store, "_atomic_write_json", fail)
    with pytest.raises(OSError, match="disk full"):
        store.save_account(
            name="replacement", email=None, account_id="a", storage_state={"cookies": []},
            cookie_id="new", auth_user="2", tier="Free", tier_checked_at=101,
            on_tier_reconcile=notify,
        )
    notify.assert_not_called()
    assert snapshot() == files
    assert store._load_registry().to_dict() == before
    assert store.get_account("a") is acc


def test_import_registry_failure_rolls_back_sibling_sync(store, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    sibling = save(store, "b", user="1")
    directory = store._accounts_dir / "b"
    files = {p: p.read_bytes() for p in directory.glob("*.json")}
    monkeypatch.setattr(time, "time", lambda: NOW + 1)
    write = account_store._atomic_write_json

    def fail_registry(path, data):
        if path == store._registry_path:
            assert data["accounts"]["b"]["last_rotated_at"] == NOW + 1
            raise OSError("disk full")
        write(path, data)

    monkeypatch.setattr(account_store, "_atomic_write_json", fail_registry)
    with pytest.raises(OSError, match="disk full"):
        store.save_account(
            name="a", email=None, account_id="a", cookie_id="new",
            storage_state={"cookies": [
                {"name": "SAPISID", "value": "b"},
                {"name": "__Secure-1PSIDTS", "value": "new"},
            ]},
        )
    assert store.list_accounts() == [sibling]
    assert sibling.last_rotated_at == NOW
    assert {p: p.read_bytes() for p in directory.glob("*.json")} == files


@pytest.mark.parametrize("failure", ["meta", "sync", "registry"])
def test_startup_repair_failure_keeps_loaded_registry(store, monkeypatch, failure):
    acc = save(store, tier="Pro", stamp=100)
    save(store, "b")
    path = store._accounts_dir / "a" / "meta.json"
    stamp = 99 if failure == "meta" else 101
    path.write_text(json.dumps({**acc.to_dict(), "tier": "Ultra", "tier_checked_at": stamp}))
    store._registry = None
    warning = Mock()
    monkeypatch.setattr(account_store.logger, "warning", warning)
    if failure == "sync":
        monkeypatch.setattr(store, "_sync_sibling_cookies_locked", Mock(side_effect=RuntimeError("sync")))
    else:
        monkeypatch.setattr(account_store, "_atomic_write_json", Mock(side_effect=OSError("disk full")))
    assert {a.id for a in store.list_accounts()} == {"a", "b"}
    assert store.get_active_account().id == "a"
    assert store.get_account("a").tier == ("Pro" if failure == "meta" else "Ultra")
    warning.assert_called_once()


@pytest.mark.parametrize("cold", [True, False])
@pytest.mark.parametrize(
    ("registry_tier", "checked", "meta_tier", "stamp", "expected"),
    [
        ("Free", 100, "Pro", None, ("Free", 100)),
        ("Free", 100, "Pro", 99, ("Free", 100)),
        ("Ultra", 100, "Free", 101, ("Free", 101)),
        ("Ultra", None, "Free", None, ("Ultra", None)),
        ("Free", None, "Pro", None, ("Pro", None)),
    ],
)
def test_backfill_prefers_newer_evidence(
    store, cold, registry_tier, checked, meta_tier, stamp, expected
):
    acc = save(store, tier=registry_tier, stamp=checked)
    path = store._accounts_dir / "a" / "meta.json"
    path.write_text(
        json.dumps({**acc.to_dict(), "tier": meta_tier, "tier_checked_at": stamp})
    )
    if cold:
        store._registry = None
    else:
        store.reload_from_disk()
    loaded = store.get_account("a")
    assert (loaded.tier, loaded.tier_checked_at) == expected
    if cold and expected[1] is not None:
        assert persisted(store) == expected
        assert cookie_parser.get_tier_from_meta(store.get_auth_path("a")) == expected[0]


def test_failed_registry_write_restores_meta_and_memory(store, monkeypatch):
    acc = save(store, tier="Ultra", stamp=50)
    write = account_store._atomic_write_json

    def fail_registry(path, data):
        if path == store._registry_path:
            raise OSError("disk full")
        write(path, data)

    monkeypatch.setattr(account_store, "_atomic_write_json", fail_registry)
    with pytest.raises(OSError, match="disk full"):
        store.reconcile_account_tier("a", "Free", checked_at=60)
    assert (acc.tier, acc.tier_checked_at) == persisted(store) == ("Ultra", 50)


@pytest.fixture
def patrol(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    probe = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(cookie_parser, "probe_account_benefit_strict", probe)
    monkeypatch.setattr(app.asyncio, "sleep", sleep)
    monkeypatch.setattr(
        app,
        "_probe_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: pytest.fail("unexpected network request")
            )
        ),
    )
    return probe, sleep


async def test_active_pool_six_hour_boundary_stagger_and_renewal(
    store, patrol, monkeypatch
):
    probe, sleep = patrol
    save(store, "off", enabled=False)
    save(store, "expired")
    save(store, "fresh", stamp=NOW - 21599)
    save(store, "drop", "Ultra", stamp=NOW - 21600)
    save(store, "renew", user="2")
    save(store, "next", stamp=NOW - 21601)
    rotator = account_rotator.AccountRotator(store)
    rotator.get_account_stats("expired").session_expired = True
    for acc in store.list_accounts():
        rotator.get_account_stats(acc.id).last_success_ts = NOW
    monkeypatch.setattr(
        rotator,
        "_tier_allowed",
        lambda model, tier: tier == "Pro" and model == "allowed",
    )
    for model in ("allowed", "denied"):
        rotator.mark_model_locked("renew", model)
    version = rotator.state_version
    probe.side_effect = [
        BenefitProbeResult(True, 200, "ok", tier) for tier in ("Free", "Pro", "Plus")
    ]
    await app.run_idle_auth_probe_once(store, rotator)
    probe.assert_not_awaited()
    cursor = await app.run_tier_reconcile_once(store, rotator)
    assert [c.args[0]["SAPISID"] for c in probe.await_args_list] == ["drop", "renew"]
    assert probe.await_args.kwargs["auth_user"] == "2"
    sleep.assert_awaited_once_with(2.5)
    assert persisted(store, "drop") == ("Free", NOW)
    assert persisted(store, "renew") == ("Pro", NOW)
    assert persisted(store, "next") == ("Free", NOW - 21601)
    assert rotator.state_version == version + 2
    assert rotator.healing_summary()["auto_downgrades"] == 1
    assert rotator.healing_summary()["auto_upgrades"] == 1
    stats = rotator.get_account_stats("renew")
    assert stats.get_model_daily("allowed").model_locked_until == 0
    assert stats.get_model_daily("denied").model_locked_until > NOW
    await app.run_tier_reconcile_once(store, rotator, after_id=cursor)
    assert probe.await_count == 3
    assert persisted(store, "next") == ("Plus", NOW)
    assert sleep.await_args_list == [call(2.5)]


async def test_inconclusive_results_count_toward_cap_without_starvation(store, patrol):
    probe, sleep = patrol
    for aid in ("a", "b", "c"):
        save(store, aid, "Pro")
    rotator = account_rotator.AccountRotator(store)
    probe.return_value = BenefitProbeResult(True, 200, "ok")
    cursor = await app.run_tier_reconcile_once(store, rotator)
    assert probe.await_count == 2
    assert persisted(store) == ("Pro", None)
    assert rotator.healing_summary()["reconciled_count"] == 0
    await app.run_tier_reconcile_once(store, rotator, after_id=cursor)
    assert probe.await_args_list[2].args[0]["SAPISID"] == "c"
    assert sleep.await_args_list == [call(2.5), call(2.5)]


@pytest.mark.parametrize("race", ["cookie", "user", "newer", "none"])
async def test_idle_single_rpc_and_late_result(store, patrol, race):
    probe, _ = patrol
    save(store, tier="Pro")
    rotator = account_rotator.AccountRotator(store)

    async def reply(*args, **kwargs):
        if race == "cookie":
            save(store, cookie_id="replacement")
        elif race == "user":
            save(store, user="3")
        elif race == "newer":
            store.reconcile_account_tier("a", "Ultra", checked_at=NOW + 1)
        return BenefitProbeResult(True, 200, "ok", "Free")

    probe.side_effect = reply
    await app.run_idle_auth_probe_once(store, rotator)
    probe.assert_awaited_once()
    expected = {"none": ("Free", NOW), "newer": ("Ultra", NOW + 1)}
    assert persisted(store) == expected.get(race, ("Pro", None))
    assert rotator.healing_summary()["reconciled_count"] == int(race == "none")
    assert rotator.get_account_stats("a").last_auth_verified_at == (
        0 if race in ("cookie", "user") else NOW
    )


async def test_manual_detection_and_import_distinguish_unknown_from_free(
    store, patrol, monkeypatch
):
    probe, _ = patrol
    acc = save(store, tier="Ultra")
    service = AccountService(store)
    rotator = account_rotator.AccountRotator(store)
    state = SimpleNamespace(rotator=rotator)
    monkeypatch.setattr(routes_accounts, "get_runtime_state", lambda: state)
    probe.return_value = BenefitProbeResult(True, 200, "ok")
    assert (await routes_accounts.detect_account_tier(acc.id, service)).tier == "Ultra"
    item = routes_accounts.ImportCookiesRequest(cookies="SAPISID=new", email=acc.email)
    await routes_accounts._save_import(service, state, item, "a")
    assert persisted(store) == ("Ultra", None)
    probe.return_value = BenefitProbeResult(True, 200, "ok", "Free")
    await routes_accounts._save_import(service, state, item, "a")
    assert persisted(store) == ("Free", NOW)
    assert rotator.healing_summary()["auto_downgrades"] == 1
    probe.return_value = BenefitProbeResult(True, 200, "ok", "Pro")
    assert (await routes_accounts.detect_account_tier(acc.id, service)).tier == "Pro"
    assert rotator.healing_summary()["auto_upgrades"] == 1


async def test_import_commits_generation_and_confirmed_free_together(
    store, patrol, monkeypatch
):
    probe, _ = patrol
    acc = save(store, tier="Ultra")
    service = AccountService(store)
    rotator = account_rotator.AccountRotator(store)
    state = SimpleNamespace(rotator=rotator)
    probe.return_value = BenefitProbeResult(True, 200, "ok", "Free")
    snapshots = []
    write = account_store._atomic_write_json

    def capture(path, data):
        if path.name == "meta.json":
            snapshots.append((data["cookie_id"], data["tier"], data["tier_checked_at"]))
        write(path, data)

    monkeypatch.setattr(account_store, "_atomic_write_json", capture)
    item = routes_accounts.ImportCookiesRequest(cookies="SAPISID=new", email=acc.email)
    saved, _ = await routes_accounts._save_import(service, state, item, "a")
    assert saved.cookie_id != acc.cookie_id
    assert snapshots == [(saved.cookie_id, "Free", NOW)]
    assert not store.reconcile_account_tier(
        "a", "Pro", expected_cookie_id=acc.cookie_id
    )
    store._registry = None
    assert store.get_account("a").tier == "Free"


def shared_session(rotating):
    return {
        "cookies": [
            {"name": "SAPISID", "value": "shared"},
            {"name": "__Secure-1PSIDTS", "value": rotating},
        ]
    }


@pytest.mark.parametrize("stamp", [104, 105])
def test_sibling_sync_respects_strictly_newer_evidence(store, stamp):
    store.save_account(
        name="a", account_id="a", email=None, storage_state=shared_session("current"),
        tier="Pro", tier_checked_at=105,
    )
    store.save_account(
        name="b", account_id="b", email=None, storage_state=shared_session("incoming"),
        auth_user="1", cookie_id="batch", tier="Free", tier_checked_at=stamp,
    )
    cookies = cookie_parser.load_cookies_from_auth_file(store.get_auth_path("a"))
    assert cookies["__Secure-1PSIDTS"] == ("current" if stamp < 105 else "incoming")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("row_stamp", "sibling_stamp"), [(104, 104), (104, None), (None, 104), (104, 106)]
)
def test_stale_batch_cannot_sync_over_newer_sibling(store, reverse, row_stamp, sibling_stamp):
    newer = store.save_account(
        name="a", account_id="a", email="a@example.invalid", cookie_id="new",
        storage_state=shared_session("fresh"), tier="Ultra", tier_checked_at=105,
    )
    path = store.get_auth_path(newer.id)
    before = path.read_bytes()
    rows = [
        {"auth_user": "0", "email": newer.email, "tier": "Free", "tier_checked_at": row_stamp},
        {
            "auth_user": "1",
            "email": "b@example.invalid",
            "tier": "Free",
            "tier_checked_at": sibling_stamp,
        },
        {
            "auth_user": "2",
            "email": "c@example.invalid",
            "tier": "Free",
            "tier_checked_at": None,
        },
    ]
    if reverse:
        rows.reverse()
    results = save_probed_accounts(
        AccountService(store), None, rows, shared_session("stale"), prefix="test", cookie_id="old",
    )
    assert {a.auth_user: a.cookie_id for a in results} == {"0": "new", "1": "old", "2": "old"}
    assert path.read_bytes() == before
    assert persisted(store) == ("Ultra", 105)
    sibling = next(a for a in results if a.auth_user == "1")
    assert persisted(store, sibling.id) == ("Free", sibling_stamp)


def test_unstamped_sibling_import_cannot_overwrite_confirmed_sibling(store):
    newer = store.save_account(
        name="a", account_id="a", email="a@example.invalid", cookie_id="new",
        storage_state=shared_session("fresh"), tier="Ultra", tier_checked_at=105,
    )
    path = store.get_auth_path(newer.id)
    before = path.read_bytes()
    sibling = store.save_account(
        name="b", account_id="b", email="b@example.invalid", auth_user="1", cookie_id="old",
        storage_state=shared_session("stale"), tier="Free", tier_checked_at=None,
    )
    assert sibling.cookie_id == "old"
    assert path.read_bytes() == before
    assert persisted(store) == ("Ultra", 105)


def test_unstamped_existing_sibling_reimport_cannot_inherit_freshness_over_sibling(store):
    a = store.save_account(
        name="a", account_id="a", email="a@example.invalid", cookie_id="a_new",
        storage_state=shared_session("fresh"), tier="Ultra", tier_checked_at=105,
    )
    store.save_account(
        name="b", account_id="b", email="b@example.invalid", auth_user="1", cookie_id="b_hist",
        storage_state=shared_session("fresh"), tier="Pro", tier_checked_at=106,
    )
    path_a = store.get_auth_path(a.id)
    before_a = path_a.read_bytes()
    reimported_b = store.save_account(
        name="b", account_id="b", email="b@example.invalid", auth_user="1", cookie_id="b_reimp",
        storage_state=shared_session("stale"), tier="Free", tier_checked_at=None,
    )
    assert reimported_b.cookie_id == "b_reimp"
    assert persisted(store, "b") == ("Pro", 106)
    assert path_a.read_bytes() == before_a
    assert persisted(store, "a") == ("Ultra", 105)


def test_multi_user_import_preserves_only_inconclusive_paid_tier(store):

    save(store, "a", "Pro")
    save(store, "b", "Ultra", user="1")
    service = AccountService(store)
    rotator = account_rotator.AccountRotator(store)
    accounts = save_probed_accounts(
        service,
        rotator,
        [
            {
                "auth_user": "0",
                "email": "a@example.invalid",
                "tier": "Free",
                "tier_checked_at": NOW,
            },
            {
                "auth_user": "1",
                "email": "b@example.invalid",
                "tier": "Free",
                "tier_checked_at": None,
            },
        ],
        {"cookies": [{"name": "SAPISID", "value": "shared"}]},
        prefix="test",
        cookie_id="new",
    )
    assert [a.id for a in accounts] == ["a", "b"]
    assert persisted(store) == ("Free", NOW)
    assert persisted(store, "b") == ("Ultra", None)
    assert rotator.healing_summary()["reconciled_count"] == 1


async def test_stagger_rechecks_health_and_freshness(store, patrol):
    probe, sleep = patrol
    save(store, "a")
    save(store, "b")
    save(store, "c")
    rotator = account_rotator.AccountRotator(store)
    probe.return_value = BenefitProbeResult(True, 200, "ok", "Pro")

    async def during_stagger(_seconds):
        store.reconcile_account_tier("b", "Ultra", checked_at=NOW)
        rotator.get_account_stats("c").verification_required = True

    sleep.side_effect = during_stagger
    await app.run_tier_reconcile_once(store, rotator)
    probe.assert_awaited_once()
    assert persisted(store, "b") == ("Ultra", NOW)
    assert persisted(store, "c") == ("Free", None)


async def test_closed_gate_prevents_both_patrols(store, patrol, monkeypatch):
    probe, _ = patrol
    save(store, tier="Ultra")
    rotator = account_rotator.AccountRotator(store)
    monkeypatch.setattr(app, "egress_blocked", lambda: True)
    await app.run_tier_reconcile_once(store, rotator)
    await app.run_idle_auth_probe_once(store, rotator)
    probe.assert_not_awaited()
    assert persisted(store) == ("Ultra", None)


def test_startup_does_not_merge_another_cookie_generation(store):
    acc = save(store, tier="Pro", stamp=100)
    path = store._accounts_dir / "a" / "meta.json"
    foreign = {
        **acc.to_dict(),
        "cookie_id": "another",
        "tier": "Free",
        "tier_checked_at": 101,
    }
    path.write_text(json.dumps(foreign))
    store._registry = None
    assert store.get_account("a").tier == "Pro"
    assert json.loads(path.read_bytes()) == foreign
