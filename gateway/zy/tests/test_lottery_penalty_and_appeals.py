"""End-to-end tests for 4-Window Weighted Lottery, Pool Rollover, Inverse-Quota Probability,
Consecutive-Loss Pity, Midnight Waste Audit DEBUFF, Stateless Anti-Junk Detector, and Appeals.
"""

from __future__ import annotations

import json
import secrets
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from gateway.zy.tests.matrix_samples import allow_tw_egress, sample_capacity
from gateway import gateway as gw  # noqa: E402
from gateway.zy import db as zy_db, discord_auth, lottery_engine  # noqa: E402
from gateway.zy._db.lottery_ops import WindowChangedError  # noqa: E402


class _MockUpstream:
    async def request(self, method: str, url: str, headers: dict[str, str] | None = None, content: bytes = b"") -> httpx.Response:
        if url.endswith("/v1/models"):
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "gemma-4-31b-it", "object": "model", "owned_by": "google-aistudio-playground"},
                        {"id": "gemini-nano-banana-3", "object": "model", "owned_by": "google-aistudio-playground"},
                        {"id": "pg-gemini-4-neon", "object": "model", "owned_by": "google-aistudio-playground"},
                        {"id": "pg-gemini-4-neon-xhigh", "object": "model", "owned_by": "google-aistudio-playground"},
                        {"id": "pg-gemini-4-carbon", "object": "model", "owned_by": "google-aistudio-playground"},
                    ],
                },
                request=httpx.Request(method, url),
            )
        return httpx.Response(
            200,
            content=json.dumps(
                {
                    "id": "chatcmpl-lot",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "剧情推进回复"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 64, "completion_tokens": 32, "total_tokens": 96},
                }
            ).encode("utf-8"),
            headers={"content-type": "application/json"},
            request=httpx.Request(method, url),
        )

    async def get(self, url: str, **kwargs) -> httpx.Response:
        if url.endswith("/rotation/matrix"):
            return httpx.Response(
                200,
                json={
                    "pool_totals": {
                        "gemini-4-carbon": {"limit": 100, "remaining": 95, "available_accounts": 1},
                        "gemini-4-neon": {"limit": 100, "remaining": 100, "available_accounts": 1},
                        "gemini-3.1-pro-preview": {"limit": 150, "remaining": 150, "available_accounts": 2},
                    }
                },
                request=httpx.Request("GET", url),
            )
        return httpx.Response(404, request=httpx.Request("GET", url))

    async def aclose(self) -> None:
        return None


def test_four_window_schedule_rollover_and_single_model_lock(tmp_path: Path) -> None:
    store = zy_db.ZyStore(tmp_path / "egg.db")
    store.set_settings({"site_maintenance_closed": "0"})

    # 2026-12-19 00:00:00 PST == 2026-12-19 08:00:00 UTC == 2026-12-19 16:00:00 Beijing Time (Window 1 open!)
    w1_open_ts = datetime(2026, 12, 19, 8, 5, 0, tzinfo=timezone.utc).timestamp()
    w1_close_ts = datetime(2026, 12, 19, 8, 31, 0, tzinfo=timezone.utc).timestamp()
    # Window 2: 20:00 BJT == 12:00 UTC
    w2_open_ts = datetime(2026, 12, 19, 12, 5, 0, tzinfo=timezone.utc).timestamp()
    w2_close_ts = datetime(2026, 12, 19, 12, 31, 0, tzinfo=timezone.utc).timestamp()

    _, k_alice = store.issue_or_get_discord_key(discord_id="u_alice", username="alice", guild_id="1134557553011998840")
    _, k_bob = store.issue_or_get_discord_key(discord_id="u_bob", username="bob", guild_id="1134557553011998840")

    sample_capacity(store, w1_open_ts, carbon=80, neon=160)
    store.tick_lottery_and_audits(now=w1_open_ts)
    state1 = store.get_portal_lottery_state("u_alice", now=w1_open_ts)
    assert [w["label_bjt"] for w in state1["windows"]] == ["00:00", "10:00", "16:00", "20:00"]
    assert state1["current_open_window"]["window_idx"] == 3
    p4c_w1 = next(p for p in state1["pools"] if p["id"] == "pg-gemini-4-carbon")
    assert p4c_w1["window_pool_available"] == 20

    # Both flagship pools accept 10 to 30 calls per application.
    p4n_w1 = next(p for p in state1["pools"] if p["id"] == "pg-gemini-4-neon")
    for pool in (p4c_w1, p4n_w1):
        assert (pool["min_claim"], pool["max_claim"]) == (10, 30)
    try:
        store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-carbon", 5, now=w1_open_ts)
        assert False, "Expected ValueError for < 10 on pg-gemini-4-carbon"
    except ValueError as e:
        assert "10 ~ 30" in str(e)

    try:
        store.submit_or_update_lottery_application("u_bob", "pg-gemini-4-neon", 9, now=w1_open_ts)
        assert False, "Expected ValueError for < 10 on pg-gemini-4-neon"
    except ValueError as e:
        assert "10 ~ 30" in str(e)

    # Alice applies for 15 on pg-gemini-4-carbon, then modifies to 12 before window closes
    store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-carbon", 15, now=w1_open_ts)
    res_mod = store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-carbon", 12, now=w1_open_ts + 60)
    assert res_mod["requested_quota"] == 12

    # Before Window 1 closes, Alice still has NO active grant yet (sealed draw waits for close!)
    dec_early = store.acquire_quota_slot(k_alice["key_value"], "pg-gemini-4-carbon", now=w1_open_ts + 120)
    assert dec_early.allowed is False and dec_early.error_type == "no_active_claim"

    # The first draw uses its own fresh snapshot. Later draws recalculate from remaining supply.
    sample_capacity(store, w1_close_ts, carbon=80, neon=160)
    store.tick_lottery_and_audits(now=w1_close_ts)
    state_after_w1 = store.get_portal_lottery_state("u_alice", now=w1_close_ts)
    w1_info = state_after_w1["windows"][2]
    assert w1_info["settled"] is True and w1_info["server_seed"] is not None
    ag = state_after_w1["my_status"]["active_grant"]
    assert ag is not None and ag["bucket_id"] == "pg-gemini-4-carbon" and ag["granted_quota"] == 12

    # Calling pg-gemini-4-carbon succeeds, calling pg-gemini-4-neon is blocked (`model_not_claimed`)!
    dec_4c = store.acquire_quota_slot(k_alice["key_value"], "流式扛截断-pg-gemini-4-carbon-high", now=w1_close_ts + 10)
    assert dec_4c.allowed is True
    store.commit_quota_slot(dec_4c.reservation)

    dec_4n = store.acquire_quota_slot(k_alice["key_value"], "pg-gemini-4-neon-xhigh", now=w1_close_ts + 15)
    assert dec_4n.allowed is False and dec_4n.error_type == "model_not_claimed"

    # One call spent, three regular draws left. The current grant expires at the draw.
    sample_capacity(store, w2_open_ts, carbon=79)
    store.tick_lottery_and_audits(now=w2_open_ts)
    state_w2 = store.get_portal_lottery_state("u_bob", now=w2_open_ts)
    p4c_w2 = next(p for p in state_w2["pools"] if p["id"] == "pg-gemini-4-carbon")
    assert p4c_w2["window_pool"] == 79 // 3
    assert "headroom" not in p4c_w2
    assert store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-neon", 30, now=w2_open_ts)["ok"]

    # A custom grant surviving the draw still blocks simultaneous enrollment.
    store.grant_direct_ticket("u_bob", "4C", 10, now=w2_open_ts, duration_minutes=60)
    with pytest.raises(ValueError, match="仍有效"):
        store.submit_or_update_lottery_application("u_bob", "pg-gemini-4-neon", 30, now=w2_open_ts)
    bob = store.get_portal_lottery_state("u_bob", now=w2_open_ts)["my_status"]["active_grant"]
    store.release_active_grant("u_bob", grant_id=bob["grant_id"], grant_gen=bob["grant_gen"], now=w2_open_ts + 5)

    # Returning Alice's expiring grant cannot double-credit the same 11 tickets.
    rel = store.release_active_grant("u_alice", grant_id=ag["grant_id"], grant_gen=ag["grant_gen"], now=w2_open_ts + 10)
    assert rel["ok"] is True and rel["returned"] == 11 and rel["exempt"] is True

    sample_capacity(store, w2_open_ts + 15, carbon=79)
    state_w2_after_rel = store.get_portal_lottery_state("u_alice", now=w2_open_ts + 15)
    p4c_w2_new = next(p for p in state_w2_after_rel["pools"] if p["id"] == "pg-gemini-4-carbon")
    assert p4c_w2_new["window_pool_available"] == 79 // 3
    app_4n = store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-neon", 30, now=w2_open_ts + 20)
    assert app_4n["ok"] is True
    sample_capacity(store, w2_close_ts)
    store.tick_lottery_and_audits(now=w2_close_ts)
    dec_4n_ok = store.acquire_quota_slot(k_alice["key_value"], "pg-gemini-4-neon-xhigh", now=w2_close_ts + 5)
    assert dec_4n_ok.allowed is True
    store.commit_quota_slot(dec_4n_ok.reservation)


_OPEN_TS = datetime(2026, 12, 19, 8, 5, tzinfo=timezone.utc).timestamp()  # 16:05 BJT
_DAY = "2026-12-19"
_EXPECTED = {"expected_pt_date": _DAY, "expected_window_idx": 3}
_APPLICATION = {"bucket_id": "pg-gemini-4-carbon", "requested_quota": 12}
_CHANGED = "当前摇号锅次已切换或已关窗，请确认新锅次后重新操作。"
_INVALID_EXPECTATIONS = [
    {"expected_pt_date": _DAY},
    {"expected_window_idx": 0},
    *[dict(_EXPECTED, expected_pt_date=day) for day in ("", "2026-02-30", "20261219", 20261219)],
    *[dict(_EXPECTED, expected_window_idx=idx) for idx in (False, True, "3", 3.0, None)],
]


@pytest.fixture
def lottery_store(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(time, "time", lambda: _OPEN_TS)
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    store.issue_or_get_discord_key(discord_id="u_alice", username="alice", guild_id="1134557553011998840")
    sample_capacity(store, _OPEN_TS)
    store.tick_lottery_and_audits(now=_OPEN_TS)
    return store


@pytest.fixture
def lottery_client(lottery_store, monkeypatch):
    user = lottery_store.get_discord_user("u_alice")
    session = discord_auth.issue_portal_session("u_alice", session_ver=user["session_ver"])
    # The fixture controls time and settlement, so don't start the background ticker.
    with closing(TestClient(gw.app)) as client:
        monkeypatch.setattr(gw, "_client", _MockUpstream())
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, session)
        yield client


def test_portal_release_requires_current_grant_generation(lottery_store, lottery_client):
    def issue():
        lottery_store.grant_direct_ticket("u_alice", "4C", 10, duration_minutes=60)
        grant, = lottery_client.get("/api/portal/lottery").json()["my_status"]["active_grants"]
        return {key: grant[key] for key in ("grant_id", "grant_gen")}

    path = "/api/portal/lottery/release"
    old, current = issue(), issue()
    assert current["grant_id"] == old["grant_id"] and current["grant_gen"] == old["grant_gen"] + 1
    for body in ({}, {"grant_id": old["grant_id"]}, {"grant_gen": current["grant_gen"]}):
        assert lottery_client.post(path, json=body).status_code == 400
    assert lottery_client.post(path, json=old).status_code == 409
    released = lottery_client.post(path, json=current)
    assert released.status_code == 200 and released.json()["returned"] == 10
    assert not released.json()["lottery"]["my_status"]["active_grants"]


def _application_rows(store):
    with closing(store._connect()) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM lottery_applications ORDER BY id")]


def test_expected_window_store_validation_and_explicit_now(lottery_store, monkeypatch):
    store = lottery_store
    monkeypatch.setattr(time, "time", lambda: _OPEN_TS + 1800)
    for params in _INVALID_EXPECTATIONS:
        with pytest.raises(ValueError, match="无效的预期摇号锅次参数"):
            store.submit_or_update_lottery_application("u_alice", **_APPLICATION, now=_OPEN_TS, **params)
        with pytest.raises(ValueError, match="无效的预期摇号锅次参数"):
            store.cancel_lottery_application("u_alice", now=_OPEN_TS, **params)
    assert not _application_rows(store)
    assert store.submit_or_update_lottery_application("u_alice", **_APPLICATION, now=_OPEN_TS, **_EXPECTED)["ok"]
    assert store.cancel_lottery_application("u_alice", now=_OPEN_TS, **_EXPECTED)["ok"]
    assert _application_rows(store)[0]["status"] == "cancelled"


@pytest.mark.parametrize("action", ["apply", "cancel"])
@pytest.mark.parametrize("offset", [1800, 4 * 3600], ids=["closed", "next-window"])
def test_expected_window_rechecks_time_after_begin(lottery_store, monkeypatch, action, offset):
    store = lottery_store
    store.submit_or_update_lottery_application("u_alice", **_APPLICATION, **_EXPECTED)
    connect = store._connect
    clock = _OPEN_TS

    def advance_on_begin(sql):
        nonlocal clock
        if sql == "BEGIN IMMEDIATE":
            clock = _OPEN_TS + offset

    def connect_with_trace():
        conn = connect()
        conn.set_trace_callback(advance_on_begin)
        return conn

    monkeypatch.setattr(time, "time", lambda: clock)
    monkeypatch.setattr(store, "_connect", connect_with_trace)
    with closing(connect()) as observer:
        # Observe commits on any table, including peer tombstones and settlements.
        before = observer.execute("PRAGMA data_version").fetchone()[0]
        with pytest.raises(WindowChangedError, match=_CHANGED):
            if action == "apply":
                store.submit_or_update_lottery_application("u_alice", _APPLICATION["bucket_id"], 15, **_EXPECTED)
            else:
                store.cancel_lottery_application("u_alice", **_EXPECTED)
        assert observer.execute("PRAGMA data_version").fetchone()[0] == before


@pytest.mark.parametrize("expected", [_EXPECTED, {"expected_bjt_date": _DAY, "expected_window_idx": 3}, {}])
def test_portal_lottery_same_window_and_legacy(lottery_store, lottery_client, expected):
    applied = lottery_client.post("/api/portal/lottery/apply", json={**_APPLICATION, **expected})
    assert applied.status_code == 200 and applied.json()["window_idx"] == 3
    assert _application_rows(lottery_store)[0]["status"] == "pending"
    # Legacy clients send no body at all on cancellation.
    cancelled = lottery_client.post("/api/portal/lottery/cancel", json=expected or None)
    assert cancelled.status_code == 200 and cancelled.json()["ok"]
    assert _application_rows(lottery_store)[0]["status"] == "cancelled"


@pytest.mark.parametrize("action", ["apply", "cancel"])
def test_portal_lottery_invalid_expectations(lottery_store, lottery_client, action):
    for params in _INVALID_EXPECTATIONS:
        body = {**_APPLICATION, **params} if action == "apply" else params
        response = lottery_client.post(f"/api/portal/lottery/{action}", json=body)
        assert response.status_code == 400, params
        assert response.json() == {"ok": False, "message": "无效的预期摇号锅次参数"}
    assert not _application_rows(lottery_store)


@pytest.mark.parametrize("action", ["apply", "cancel"])
@pytest.mark.parametrize("offset,day,idx,open_idx", [
    (0, "2026-12-18", 3, 3),  # Same index on another day
    (0, _DAY, 0, 3),          # A stale bonus window must not disable validation
    (4 * 3600, _DAY, 3, 4),
    (1800, _DAY, 3, None),
])
def test_portal_lottery_window_changed(lottery_store, lottery_client, monkeypatch, action, offset, day, idx, open_idx):
    store = lottery_store
    now = _OPEN_TS + offset
    monkeypatch.setattr(time, "time", lambda: now)
    sample_capacity(store, now)
    if open_idx is not None:
        store.submit_or_update_lottery_application("u_alice", **_APPLICATION)
    else:
        store.tick_lottery_and_audits(now=now)
    before = _application_rows(store)
    read_state = store.get_portal_lottery_state
    snapshots = []

    def capture_snapshot(did):
        assert did == "u_alice"
        # A second writer can start only after the rejected transaction is released.
        with closing(store._connect()) as conn:
            conn.execute("PRAGMA busy_timeout=0")
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
        snapshots.append(read_state(did))
        return snapshots[-1]

    monkeypatch.setattr(store, "get_portal_lottery_state", capture_snapshot)
    body = {"expected_pt_date": day, "expected_window_idx": idx}
    if action == "apply":
        body.update(bucket_id=_APPLICATION["bucket_id"], requested_quota=15)
    response = lottery_client.post(f"/api/portal/lottery/{action}", json=body)
    assert response.status_code == 409
    (snapshot,) = snapshots
    assert (snapshot["current_open_window"] or {}).get("window_idx") == open_idx
    assert response.json() == {"ok": False, "code": "window_changed", "message": _CHANGED, "lottery": snapshot}
    assert _application_rows(store) == before


def test_portal_lottery_zero_index_bonus_window(lottery_store, lottery_client, monkeypatch):
    store = lottery_store
    now = _OPEN_TS + 1800
    monkeypatch.setattr(time, "time", lambda: now)
    sample_capacity(store, now)
    bonus = store.admin_open_bonus_window(now=now)
    # The admin allocator currently starts at 9. Exercise a zero-index bonus row.
    with closing(store._connect()) as conn:
        conn.execute("UPDATE lottery_windows SET window_idx=0 WHERE pt_date=? AND window_idx=? AND is_bonus=1",
                     (bonus["pt_date"], bonus["window_idx"]))
        conn.commit()
    expected = {"expected_pt_date": bonus["pt_date"], "expected_window_idx": 0}
    applied = lottery_client.post("/api/portal/lottery/apply", json={**_APPLICATION, **expected})
    assert applied.status_code == 200 and applied.json()["window_idx"] == 0
    cancelled = lottery_client.post("/api/portal/lottery/cancel", json=expected)
    assert cancelled.status_code == 200 and cancelled.json()["ok"]
    assert _application_rows(store)[0]["status"] == "cancelled"


def test_inverse_quota_probability_and_skip_to_fill_smaller_applicant() -> None:
    # 1. Statistical proof: requesting 10 calls (weight=1.0) beats requesting 30 calls (weight=(10/30)^1.2=0.2676)
    low_wins = 0
    high_wins = 0
    trials = 400
    w_low = lottery_engine.compute_applicant_weight(requested_quota=10, min_claim=10, alpha=1.2)
    w_high = lottery_engine.compute_applicant_weight(requested_quota=30, min_claim=10, alpha=1.2)
    assert w_low == 1.0 and 0.25 < w_high < 0.28

    for i in range(trials):
        drawn, _ = lottery_engine.run_weighted_bucket_draw(
            server_seed=f"seed_{i}",
            pt_date="2026-12-19",
            window_idx=1,
            bucket_id="4C",
            pool_available=30,  # Only enough for ONE winner if high wins, or high vs low head-to-head when pool=25..
            applicants=[
                {"discord_id": "low_asker", "requested_quota": 20, "weight": w_low},
                {"discord_id": "high_asker", "requested_quota": 20, "weight": w_high},
            ],
        )
        winner = next(x["discord_id"] for x in drawn if x["won"])
        if winner == "low_asker":
            low_wins += 1
        else:
            high_wins += 1
    assert low_wins > high_wins * 2, f"Expected low_asker to win >>2x more often, got {low_wins} vs {high_wins}"

    # 2. Full-grant skip-and-fill: if pool_available=15 and a 30-call applicant ranks #1, they are skipped and #2 (10-call) wins full 10, leaving 5 to roll over!
    drawn_skip, rem = lottery_engine.run_weighted_bucket_draw(
        server_seed="fixed_seed",
        pt_date="2026-12-19",
        window_idx=1,
        bucket_id="4C",
        pool_available=15,
        applicants=[
            {"discord_id": "big_30", "requested_quota": 30, "weight": 100.0},
            {"discord_id": "small_10", "requested_quota": 10, "weight": 0.1},
        ],
    )
    by_user = {x["discord_id"]: x for x in drawn_skip}
    assert by_user["big_30"]["won"] is False and by_user["big_30"]["granted_quota"] == 0
    assert by_user["small_10"]["won"] is True and by_user["small_10"]["granted_quota"] == 10
    assert rem == 5


def test_cycle_waste_audit_and_late_return(tmp_path: Path) -> None:
    store = zy_db.ZyStore(tmp_path / "egg.db")
    store.set_settings({"site_maintenance_closed": "0"})
    # 00:35 BJT, before the 10:30 regular draw. No open window after the free return period.
    start = datetime(2026, 12, 19, 16, 35, tzinfo=timezone.utc).timestamp()
    sample_capacity(store, start)
    store.tick_lottery_and_audits(now=start)

    def spend(key, count, now):
        for i in range(count):
            d = store.acquire_quota_slot(key, "gemini-4-carbon", now=now+i, check_rpm=False)
            assert d.allowed, d.message
            store.commit_quota_slot(d.reservation)

    keys = {}
    for did, quota, used in (("zero", 20, 0), ("moderate", 10, 4), ("high", 20, 2)):
        _, key = store.issue_or_get_discord_key(discord_id=did, username=did)
        keys[did] = key["key_value"]
        grant = store.grant_direct_ticket(did, "4C", quota, window_idx=1, now=start)
        spend(keys[did], used, start)
    active = store.get_portal_lottery_state("high", now=start)["my_status"]["active_grant"]
    with pytest.raises(ValueError, match="20%"):
        store.release_active_grant("high", grant_id=active["grant_id"], grant_gen=active["grant_gen"], now=start + 10801)
    end = grant["expires_at"]
    store.tick_lottery_and_audits(now=end-1)
    assert all(store.get_discord_user(did)["penalty_stacks"] == 0 for did in keys)
    sample_capacity(store, end)
    store.tick_lottery_and_audits(now=end)
    assert [store.get_discord_user(did)["penalty_stacks"] for did in keys] == [2, 0, 1]

    # 80% usage in the next cycle removes one stack.
    sample_capacity(store, end+10)
    next_grant = store.grant_direct_ticket("high", "4C", 10, window_idx=2, now=end+10)
    spend(keys["high"], 8, end+10)
    sample_capacity(store, next_grant["expires_at"])
    store.tick_lottery_and_audits(now=next_grant["expires_at"])
    assert store.get_discord_user("high")["penalty_stacks"] == 0

def test_stateless_anti_junk_detector_freeze_and_portal_appeal_flow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    lottery_engine.REPEAT_TRACKER.reset()
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    allow_tw_egress(store)
    _, k_spam = store.issue_or_get_discord_key(discord_id="u_spammer", username="spammer", guild_id="1134557553011998840")
    # Start user with 1 existing waste stack; triggering junk abuse (+2) will push them to 3 stacks -> FROZEN!
    store.update_discord_user("u_spammer", {"penalty_stacks": 1})
    sample_capacity(store)
    store.grant_direct_ticket("u_spammer", "pg-gemini-4-carbon", 15)

    sso_tok = secrets.token_urlsafe(32)
    t_path = zy_db.default_db_path().parent / ".ssh_sso_ticket.json"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    t_path.write_text(json.dumps({"ticket": sso_tok, "exp": time.time() + 60}), encoding="utf-8")

    mock_up = _MockUpstream()
    with closing(TestClient(gw.app)) as client:
        monkeypatch.setattr(gw, "_client", mock_up)

        # Verify /v1/models returns ONLY 1:1 clean GGGateway pg-* base models (no -缓存, no 抗截断-, no -xhigh clutter, no 查询额度), floating claimed pg-gemini-4-carbon first!
        r_models = client.get("/v1/models", headers={"Authorization": f"Bearer {k_spam['key_value']}"})
        assert r_models.status_code == 200
        m_ids = [m["id"] for m in r_models.json()["data"]]
        assert "pg-gemini-4-neon" in m_ids and "pg-gemini-4-carbon" in m_ids
        assert not any(mid.endswith(("-缓存", "-xhigh", "-high", "-low", "-medium", "-minimal")) for mid in m_ids)
        assert not any(mid.startswith(("抗截断-", "流式扛截断-")) for mid in m_ids)
        assert "查询额度" not in m_ids
        assert "gemma-4-31b-it" not in m_ids and "gemini-nano-banana-3" not in m_ids
        assert m_ids[0] == "pg-gemini-4-carbon"

        # 3 short "1" test calls are tolerated (strikes 1..3), 4th meaningless call triggers junk_abuse_blocked (+2 stacks -> 3 stacks FROZEN!)
        for idx in range(3):
            r_ok = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {k_spam['key_value']}"},
                json={"model": "gemini-4-carbon", "messages": [{"role": "user", "content": "1"}]},
            )
            assert r_ok.status_code == 200

        r_junk = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {k_spam['key_value']}"},
            json={"model": "gemini-4-carbon", "messages": [{"role": "user", "content": "1"}]},
        )
        assert r_junk.status_code == 403
        assert r_junk.json()["error"]["type"] == "junk_abuse_blocked"

        # Verify ZERO prompt payload was stored in request_logs!
        logs = store.query_logs(discord_id="u_spammer", include_payload=True)
        assert all(l["request_payload"] is None for l in logs)

        u_frozen = store.get_discord_user("u_spammer")
        assert u_frozen is not None
        assert u_frozen["penalty_stacks"] == 3 and u_frozen["application_frozen"] is True

        # User logs into Portal -> sees frozen status and submits an appeal
        sess = discord_auth.issue_portal_session("u_spammer", session_ver=u_frozen["session_ver"])
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, sess)

        r_ap = client.post(
            "/api/portal/appeals",
            json={"reason": "刚才在调试酒馆连接预设不小心连点了四次短消息，保证以后正常聊天，申请解封！"},
        )
        assert r_ap.status_code == 200 and r_ap.json()["ok"] is True
        appeal_id = r_ap.json()["appeal_id"]

        # Duplicate pending appeal is rejected
        assert client.post("/api/portal/appeals", json={"reason": "重复提交刷屏测试"}).status_code == 400

        # Admin resolves appeal with `clear` + reply
        r_sso = client.get(f"/__zy/admin/ssh-sso?t={sso_tok}", follow_redirects=False)
        for ck, cv in r_sso.cookies.items():
            client.cookies.set(ck, cv)
        csrf = client.get("/__zy/admin/csrf").json()["csrf"]

        r_res = client.post(
            f"/__zy/admin/appeals/{appeal_id}/resolve",
            headers={"X-CSRF-Token": csrf},
            json={"decision": "clear", "admin_reply": "核实为调试误触，已为你清零惩罚并恢复申请窗口资格。"},
        )
        assert r_res.status_code == 200
        assert r_res.json()["user"]["penalty_stacks"] == 0
        assert r_res.json()["user"]["application_frozen"] is False
        assert r_res.json()["appeal"]["status"] == "approved"
