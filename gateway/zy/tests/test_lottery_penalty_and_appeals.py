"""End-to-end tests for 4-Window Weighted Lottery, Pool Rollover, Inverse-Quota Probability,
Consecutive-Loss Pity, Midnight Waste Audit DEBUFF, Stateless Anti-Junk Detector, and Appeals.
"""

from __future__ import annotations

import json
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from gateway import gateway as gw  # noqa: E402
from gateway.zy import db as zy_db, discord_auth, lottery_engine  # noqa: E402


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
    # Set 4C manual daily pool = 80 -> 4 windows get 20, 20, 20, 20 base shares
    store.upsert_bucket("pg-gemini-4-carbon", daily_pool_override=80)
    store.upsert_bucket("pg-gemini-4-neon", daily_pool_override=160)

    # 2026-12-19 00:00:00 PST == 2026-12-19 08:00:00 UTC == 2026-12-19 16:00:00 Beijing Time (Window 1 open!)
    w1_open_ts = datetime(2026, 12, 19, 8, 5, 0, tzinfo=timezone.utc).timestamp()
    w1_close_ts = datetime(2026, 12, 19, 8, 31, 0, tzinfo=timezone.utc).timestamp()
    # Window 2: 20:00 BJT == 12:00 UTC
    w2_open_ts = datetime(2026, 12, 19, 12, 5, 0, tzinfo=timezone.utc).timestamp()
    w2_close_ts = datetime(2026, 12, 19, 12, 31, 0, tzinfo=timezone.utc).timestamp()

    _, k_alice = store.issue_or_get_discord_key(discord_id="u_alice", username="alice", guild_id="1134557553011998840")
    _, k_bob = store.issue_or_get_discord_key(discord_id="u_bob", username="bob", guild_id="1134557553011998840")

    state1 = store.get_portal_lottery_state("u_alice", now=w1_open_ts)
    assert [w["label_bjt"] for w in state1["windows"]] == ["16:00", "20:00", "00:00", "10:00"]
    assert state1["current_open_window"]["window_idx"] == 1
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

    # Window 1 closes at 16:30 BJT -> Alice wins 12 on pg-gemini-4-carbon; remaining 8/20 rolls over into Window 2!
    store.tick_lottery_and_audits(now=w1_close_ts)
    state_after_w1 = store.get_portal_lottery_state("u_alice", now=w1_close_ts)
    w1_info = state_after_w1["windows"][0]
    assert w1_info["settled"] is True and w1_info["server_seed"] is not None
    ag = state_after_w1["my_status"]["active_grant"]
    assert ag is not None and ag["bucket_id"] == "pg-gemini-4-carbon" and ag["granted_quota"] == 12

    # Calling pg-gemini-4-carbon succeeds, calling pg-gemini-4-neon is blocked (`model_not_claimed`)!
    dec_4c = store.acquire_quota_slot(k_alice["key_value"], "流式扛截断-pg-gemini-4-carbon-high", now=w1_close_ts + 10)
    assert dec_4c.allowed is True
    store.commit_quota_slot(dec_4c.reservation)

    dec_4n = store.acquire_quota_slot(k_alice["key_value"], "pg-gemini-4-neon-xhigh", now=w1_close_ts + 15)
    assert dec_4n.allowed is False and dec_4n.error_type == "model_not_claimed"

    # Window 2 opens at 20:00 BJT: pg-gemini-4-carbon available pool MUST be 20 (base) + 8 (rollover) = 28!
    state_w2 = store.get_portal_lottery_state("u_bob", now=w2_open_ts)
    p4c_w2 = next(p for p in state_w2["pools"] if p["id"] == "pg-gemini-4-carbon")
    assert p4c_w2["window_base_share"] == 20
    assert p4c_w2["rollover_from_prev"] == 8
    assert p4c_w2["window_pool_available"] == 28

    # Alice still holds 11 remaining on pg-gemini-4-carbon -> blocked from applying in Window 2 until she uses or releases!
    try:
        store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-neon", 30, now=w2_open_ts)
        assert False, "Should block applying while holding active grant"
    except ValueError as e:
        assert "未用完" in str(e)

    # Alice voluntarily returns her remaining 11 calls while Window 2 is open -> immediately flows back into Window 2 pool (28 + 11 = 39) & exempts waste!
    rel = store.release_active_grant("u_alice", now=w2_open_ts + 10)
    assert rel["ok"] is True and rel["returned"] == 11 and rel["exempt"] is True

    state_w2_after_rel = store.get_portal_lottery_state("u_alice", now=w2_open_ts + 15)
    p4c_w2_new = next(p for p in state_w2_after_rel["pools"] if p["id"] == "pg-gemini-4-carbon")
    assert p4c_w2_new["window_pool_available"] == 39

    # Now Alice can apply for pg-gemini-4-neon (30 calls) in Window 2!
    app_4n = store.submit_or_update_lottery_application("u_alice", "pg-gemini-4-neon", 30, now=w2_open_ts + 20)
    assert app_4n["ok"] is True
    store.tick_lottery_and_audits(now=w2_close_ts)
    dec_4n_ok = store.acquire_quota_slot(k_alice["key_value"], "pg-gemini-4-neon-xhigh", now=w2_close_ts + 5)
    assert dec_4n_ok.allowed is True
    store.commit_quota_slot(dec_4n_ok.reservation)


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


def test_midnight_waste_audit_debuff_good_fulfillment_and_late_return_rule(tmp_path: Path) -> None:
    store = zy_db.ZyStore(tmp_path / "egg.db")
    day1_afternoon = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc).timestamp()  # 2026-12-19 PT (18:00 BJT, W2..W4 still ahead)
    day1_after_w4 = datetime(2026, 12, 20, 4, 0, 0, tzinfo=timezone.utc).timestamp()   # 2026-12-19 PT (Dec 20 12:00 BJT, W4 10:30 already closed!)
    day2_start = datetime(2026, 12, 20, 8, 5, 0, tzinfo=timezone.utc).timestamp()      # 2026-12-20 PT (past PT midnight!)

    # Materialize Day 1 windows and settle them up to day1_after_w4
    store.tick_lottery_and_audits(now=day1_afternoon)

    # User A: wins 20, uses 0 -> +2 stacks at midnight!
    _, k_a = store.issue_or_get_discord_key(discord_id="u_zero", username="zero")
    store.grant_direct_ticket("u_zero", "4C", 20, window_idx=1, now=day1_afternoon)

    # User B: wins 10, uses 4 (waste 60% > 40%) -> +1 stack at midnight!
    _, k_b = store.issue_or_get_discord_key(discord_id="u_waste", username="waste")
    store.grant_direct_ticket("u_waste", "4C", 10, window_idx=1, now=day1_afternoon)
    for i in range(4):
        d = store.acquire_quota_slot(k_b["key_value"], "gemini-4-carbon", now=day1_afternoon + i * 10, check_rpm=False)
        store.commit_quota_slot(d.reservation)

    # User C: wins 20, uses 2, tries to sneakily return remaining 18 AFTER Window 4 closed -> NOT exempt, still +1 stack (waste 90%)!
    _, k_c = store.issue_or_get_discord_key(discord_id="u_sneaky", username="sneaky")
    store.grant_direct_ticket("u_sneaky", "4C", 20, window_idx=1, now=day1_afternoon)
    for i in range(2):
        d = store.acquire_quota_slot(k_c["key_value"], "gemini-4-carbon", now=day1_afternoon + i * 10, check_rpm=False)
        store.commit_quota_slot(d.reservation)
    store.tick_lottery_and_audits(now=day1_after_w4)  # settles all 4 windows of Day 1
    try:
        rel_late = store.release_active_grant("u_sneaky", now=day1_after_w4 + 10)
        assert rel_late["exempt"] is False
    except ValueError as e:
        assert "20%" in str(e)

    # Cross Pacific Midnight into Day 2 -> triggers automatic waste audit!
    store.tick_lottery_and_audits(now=day2_start)
    assert store.get_discord_user("u_zero")["penalty_stacks"] == 2  # type: ignore[index]
    assert store.get_discord_user("u_waste")["penalty_stacks"] == 1  # type: ignore[index]
    assert store.get_discord_user("u_sneaky")["penalty_stacks"] == 1  # type: ignore[index]

    # On Day 2, User B (`u_waste`, 1 stack) wins 10 and uses 8 (waste 20% <= 40%) -> sheds 1 stack back to 0 on Day 3!
    store.grant_direct_ticket("u_waste", "4C", 10, window_idx=1, now=day2_start + 10)
    for i in range(8):
        d = store.acquire_quota_slot(k_b["key_value"], "gemini-4-carbon", now=day2_start + 20 + i * 10, check_rpm=False)
        store.commit_quota_slot(d.reservation)
    day3_start = day2_start + 86400.0
    store.tick_lottery_and_audits(now=day3_start)
    assert store.get_discord_user("u_waste")["penalty_stacks"] == 0  # type: ignore[index]


def test_stateless_anti_junk_detector_freeze_and_portal_appeal_flow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    lottery_engine.REPEAT_TRACKER.reset()
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    _, k_spam = store.issue_or_get_discord_key(discord_id="u_spammer", username="spammer", guild_id="1134557553011998840")
    # Start user with 1 existing waste stack; triggering junk abuse (+2) will push them to 3 stacks -> FROZEN!
    store.update_discord_user("u_spammer", {"penalty_stacks": 1})
    store.grant_direct_ticket("u_spammer", "pg-gemini-4-carbon", 15)

    sso_tok = secrets.token_urlsafe(32)
    t_path = zy_db.default_db_path().parent / ".ssh_sso_ticket.json"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    t_path.write_text(json.dumps({"ticket": sso_tok, "exp": time.time() + 60}), encoding="utf-8")

    mock_up = _MockUpstream()
    with TestClient(gw.app) as client:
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
