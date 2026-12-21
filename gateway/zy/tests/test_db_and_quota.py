"""Unit tests for Egg-Relay-ZY SQLite store, PT midnight reset, buckets, RPM, and concurrency safety."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from gateway.zy.buckets import is_model_allowed, normalize_base_model, resolve_bucket
from gateway.zy.db import UNLIMITED, ZyStore
from gateway.zy.time_utils import pt_date_key, seconds_until_pt_midnight


def test_default_buckets_and_model_matching(tmp_path: Path) -> None:
    store = ZyStore(tmp_path / "egg.db")
    buckets = store.list_buckets()
    ids = [b["id"] for b in buckets]
    assert ids == [
        "pg-gemini-4-carbon",
        "pg-gemini-4-neon",
        "pg-gemini-3.1-pro-preview",
        "pg-gemini-4-hydrogen",
        "pg-gemini-helium",
        "pg-gemini-3.8-flash",
        "pg-gemini-3.6-flash",
        "pg-gemini-3-flash-preview",
        "pg-gemini-3.5-flash-lite",
        "pg-gemini-3.1-flash-lite",
    ]
    by_id = {b["id"]: b for b in buckets}
    assert by_id["pg-gemini-4-carbon"]["min_claim"] == 10 and by_id["pg-gemini-4-carbon"]["max_claim"] == 30
    assert by_id["pg-gemini-4-neon"]["min_claim"] == 10 and by_id["pg-gemini-4-neon"]["max_claim"] == 30
    assert by_id["pg-gemini-3.1-pro-preview"]["min_claim"] == 10 and by_id["pg-gemini-3.1-pro-preview"]["max_claim"] == 30
    assert by_id["pg-gemini-helium"]["min_claim"] == 30 and by_id["pg-gemini-helium"]["max_claim"] == 50
    assert by_id["pg-gemini-4-hydrogen"]["min_claim"] == 30 and by_id["pg-gemini-4-hydrogen"]["max_claim"] == 50
    assert by_id["pg-gemini-3.8-flash"]["min_claim"] == 30 and by_id["pg-gemini-3.8-flash"]["max_claim"] == 50

    assert normalize_base_model("models/pg-gemini-4-carbon-high") == "gemini-4-carbon"
    assert normalize_base_model("流式扛截断-pg-gemini-4-neon-xhigh") == "gemini-4-neon"
    assert normalize_base_model("pg-gemini-helium-minimal") == "gemini-helium"
    # 1:1 per-model resolution (never lumping 3.8-flash / 3.6-flash / 3-flash-preview or 3.5-flash-lite / 3.1-flash-lite)
    assert resolve_bucket("gemini-4-carbon-high", buckets) == "pg-gemini-4-carbon"
    assert resolve_bucket("pg-gemini-4-neon-xhigh", buckets) == "pg-gemini-4-neon"
    assert resolve_bucket("pg-gemini-helium-xhigh", buckets) == "pg-gemini-helium"
    assert resolve_bucket("gemini-4-helium-high", buckets) == "pg-gemini-helium"
    assert resolve_bucket("models/gemini-4-hydrogen-low", buckets) == "pg-gemini-4-hydrogen"
    assert resolve_bucket("pg-gemini-3.1-pro-preview-high", buckets) == "pg-gemini-3.1-pro-preview"
    assert resolve_bucket("pg-gemini-3.8-flash-medium", buckets) == "pg-gemini-3.8-flash"
    assert resolve_bucket("pg-gemini-3.6-flash-minimal", buckets) == "pg-gemini-3.6-flash"
    assert resolve_bucket("pg-gemini-3-flash-preview-low", buckets) == "pg-gemini-3-flash-preview"
    assert resolve_bucket("pg-gemini-3.5-flash-lite-minimal", buckets) == "pg-gemini-3.5-flash-lite"
    assert resolve_bucket("pg-gemini-3.1-flash-lite-high", buckets) == "pg-gemini-3.1-flash-lite"
    assert resolve_bucket("gemini-nano-banana-3", buckets) == "other"
    assert resolve_bucket("gemma-4-31b-it", buckets) == "other"

    assert is_model_allowed("pg-gemini-4-carbon-high", ["pg-gemini-4-carbon"], buckets) is True
    assert is_model_allowed("pg-gemini-4-neon-low", ["pg-gemini-4-carbon"], buckets) is False
    assert is_model_allowed("gemini-4-carbon-high", ["gemini-4-carbon"], buckets) is True


def test_discord_key_rotation_preserves_daily_usage(tmp_path: Path) -> None:
    store = ZyStore(tmp_path / "egg.db")
    user, key1 = store.issue_or_get_discord_key(
        discord_id="123456789",
        username="alice",
        global_name="Alice",
        guild_id="guild-leinai",
    )
    assert user["tier_id"] == "default"
    assert key1["key_value"].startswith("sk-egg-")
    assert key1["save_payload"] is False

    # Grant an active 25-call pg-gemini-4-carbon ticket; rotating the key preserves the won ticket & used count!
    store.grant_direct_ticket("123456789", "pg-gemini-4-carbon", 25)

    # Use 2 calls on pg-gemini-4-carbon
    for _ in range(2):
        dec = store.acquire_quota_slot(key1["key_value"], "pg-gemini-4-carbon-high")
        assert dec.allowed is True
        assert dec.bucket_id == "pg-gemini-4-carbon"
        store.commit_quota_slot(dec.reservation)

    # Rotate key: old key fails, new key keeps the 2 used calls on pg-gemini-4-carbon!
    key2 = store.rotate_discord_key("123456789")
    assert key2 is not None
    assert key2["key_value"] != key1["key_value"]

    old_dec = store.acquire_quota_slot(key1["key_value"], "pg-gemini-4-carbon")
    assert old_dec.allowed is False
    assert old_dec.status_code == 401

    snap = store.get_quota_snapshot_for_key(key2)
    b4c = next(b for b in snap["buckets"] if b["id"] == "pg-gemini-4-carbon")
    b4n = next(b for b in snap["buckets"] if b["id"] == "pg-gemini-4-neon")
    assert b4c["used"] == 2 and b4c["remaining"] == 23 and b4c["claimed"] is True
    assert b4n["used"] == 0 and b4n["remaining"] == 0 and b4n["claimed"] is False


def test_failure_does_not_deduct_and_concurrency_never_overspends(tmp_path: Path) -> None:
    store = ZyStore(tmp_path / "egg.db")
    mk = store.create_manual_key(
        name="burst-test",
        bucket_limits_override={"pg-gemini-4-carbon": 2},
        rpm_override=100,
    )
    kv = mk["key_value"]

    # Failed call releases slot with 0 deduction
    dec_fail = store.acquire_quota_slot(kv, "pg-gemini-4-carbon")
    assert dec_fail.allowed is True
    store.release_quota_slot(dec_fail.reservation, record_error=True)
    snap_after_fail = store.get_quota_snapshot_for_key(mk)
    assert next(b for b in snap_after_fail["buckets"] if b["id"] == "pg-gemini-4-carbon")["used"] == 0

    # 8 concurrent threads try to grab remaining 2 slots
    results: list[bool] = []
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        d = store.acquire_quota_slot(kv, "pg-gemini-4-carbon")
        if d.allowed:
            time.sleep(0.02)
            store.commit_quota_slot(d.reservation)
        results.append(d.allowed)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(1 for r in results if r) == 2
    assert sum(1 for r in results if not r) == 6
    snap_final = store.get_quota_snapshot_for_key(mk)
    assert next(b for b in snap_final["buckets"] if b["id"] == "pg-gemini-4-carbon")["used"] == 2


def test_pt_midnight_automatic_reset(tmp_path: Path) -> None:
    store = ZyStore(tmp_path / "egg.db")
    mk = store.create_manual_key(name="pt-test", bucket_limits_override={"pg-gemini-4-hydrogen": 1}, rpm_override=100)
    kv = mk["key_value"]

    # 2026-12-17 23:59:30 PST == 2026-12-18 07:59:30 UTC
    before_midnight = datetime(2026, 12, 18, 7, 59, 30, tzinfo=timezone.utc).timestamp()
    after_midnight = datetime(2026, 12, 18, 8, 0, 5, tzinfo=timezone.utc).timestamp()

    assert pt_date_key(before_midnight) == "2026-12-17"
    assert pt_date_key(after_midnight) == "2026-12-18"
    assert 20 <= seconds_until_pt_midnight(before_midnight) <= 35

    d1 = store.acquire_quota_slot(kv, "gemini-4-hydrogen", now=before_midnight)
    assert d1.allowed is True
    store.commit_quota_slot(d1.reservation)

    d2 = store.acquire_quota_slot(kv, "gemini-4-hydrogen", now=before_midnight + 1)
    assert d2.allowed is False
    assert d2.status_code == 429

    # Crossed PT midnight -> fresh quota!
    d3 = store.acquire_quota_slot(kv, "gemini-4-hydrogen", now=after_midnight)
    assert d3.allowed is True
    store.commit_quota_slot(d3.reservation)


def test_rpm_limit_and_privacy_isolation_and_hot_backup(tmp_path: Path) -> None:
    store = ZyStore(tmp_path / "egg.db")
    mk = store.create_manual_key(name="rpm-priv", rpm_override=2, save_payload=False)
    kv = mk["key_value"]

    t0 = 1_760_000_000.0
    d1 = store.acquire_quota_slot(kv, "gemini-4-neon", now=t0)
    d2 = store.acquire_quota_slot(kv, "gemini-4-neon", now=t0 + 1)
    d3 = store.acquire_quota_slot(kv, "gemini-4-neon", now=t0 + 2)
    assert d1.allowed and d2.allowed
    assert not d3.allowed and d3.status_code == 429 and d3.retry_after >= 58
    store.release_quota_slot(d1.reservation)
    store.release_quota_slot(d2.reservation)

    # Privacy isolation: save_payload=False strips payloads even if passed
    store.record_log(
        key_id=mk["key_id"],
        key_name=mk["name"],
        model="gemini-4-neon",
        status_code=200,
        duration_ms=123.4,
        save_payload=False,
        request_payload='{"messages":[{"role":"user","content":"secret"}]}',
        response_payload='{"choices":[]}',
    )
    logs = store.query_logs(key_id=mk["key_id"], include_payload=True)
    assert len(logs) == 1
    assert logs[0]["request_payload"] is None
    assert logs[0]["response_payload"] is None
    assert logs[0]["has_payload"] is False

    # Hot backup creates valid independent SQLite file
    bk = store.hot_backup(tmp_path / "backup" / "egg_backup.db")
    assert bk.is_file()
    restored = ZyStore(bk)
    assert restored.get_key_by_value(kv) is not None
