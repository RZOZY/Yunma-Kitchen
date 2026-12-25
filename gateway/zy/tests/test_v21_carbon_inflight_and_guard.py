import sqlite3
from contextlib import closing

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway.zy.db import ZyStore


def test_carbon_inflight(tmp_path):
    path = tmp_path / "egg.db"
    store = ZyStore(path)
    _, row = store.issue_or_get_discord_key(discord_id="10002", username="carbon")
    key = row["key_value"]
    model = "pg-gemini-4-carbon"
    sample_capacity(store)
    store.grant_direct_ticket("10002", model, 2)
    first = store.acquire_quota_slot(key, model)
    assert first.allowed
    blocked = store.acquire_quota_slot(key, model + "-high")
    assert not blocked.allowed and blocked.reservation is None
    assert (blocked.status_code, blocked.error_type, blocked.retry_after) == (429, "user_carbon_inflight", 15)
    assert blocked.message == "您上一条 4C (pg-gemini-4-carbon) 请求仍在深思生成中，请等待完成或停止后再发（本次不扣饭票）。"
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT used_valid, junk_strikes FROM quota_grants").fetchone() == (0, 0)
    other = store.acquire_quota_slot(key, "pg-gemini-4-neon")
    assert other.error_type != "user_carbon_inflight"
    store.release_quota_slot(other.reservation)
    store.release_quota_slot(first.reservation)
    retry = store.acquire_quota_slot(key, model)
    assert retry.allowed
    store.release_quota_slot(retry.reservation)


def test_localize_cooldown_error(monkeypatch):
    import json
    from types import SimpleNamespace

    from gateway._gw import config_helpers

    gateway = SimpleNamespace(json=json, _CN_ERROR_HINTS=[("quota", "配额不足")])
    monkeypatch.setattr(config_helpers, "gw", lambda: gateway)

    def localize(message):
        raw = json.dumps({"error": {"message": message}}).encode()
        return json.loads(config_helpers._localize_error(raw, 429))["error"]["message"]

    message = "当前 4C (Ultra) 上游配额已耗尽冷却中，预计北京时间 08:02 自动恢复（剩余约 2 分钟，本次不扣饭票）。"
    assert localize(message) == message
    assert localize("Quota exhausted") == "配额不足（原始信息：Quota exhausted）"
