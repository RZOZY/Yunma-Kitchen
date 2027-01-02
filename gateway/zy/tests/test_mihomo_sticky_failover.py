"""Offline sticky selection through the real delay, controller and gateway APIs."""

import asyncio
import json
from collections import Counter
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import db, mihomo_mgr as mgr


ROOT = "/__zy/admin/mihomo"
TAIWAN = ["TW Fixed 1", "TW Fixed 2", "TW 1"]


class Controller:
    def __init__(self):
        self.now = "TW Fixed 1"
        self.delays = {"TW Fixed 1": 120, "TW Fixed 2": 90, "TW 1": 35, "HK-1": 1}
        self.probes = []
        self.changes = []
        self.active = self.peak = 0

    async def __call__(self, request):
        path = request.url.path
        if request.method == "GET" and path == "/proxies":
            return httpx.Response(200, json={"proxies": {
                "hidden": {"type": "Selector", "hidden": True, "all": ["HK-1"]},
                "main": {"type": "Selector", "now": self.now,
                         "all": [*self.delays, "TW-auto", "TW 剩余流量", "台湾 到期", "DIRECT"]},
                "TW-auto": {"type": "URLTest", "all": TAIWAN, "now": "TW Fixed 1"},
                **{name: {"type": "Shadowsocks"} for name in self.delays},
            }})
        if request.method == "GET" and path.endswith("/delay"):
            name = path.split("/")[-2]
            assert request.url.params["url"] == "https://aistudio.google.com/generate_204"
            assert request.url.params["timeout"] == "2000"
            self.probes.append(name)
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)  # Give concurrent probes a chance to enter.
            self.active -= 1
            if self.delays[name] == -1:
                raise httpx.ReadTimeout(name)
            return httpx.Response(200, json={"delay": self.delays[name]})
        if request.method == "PUT" and path == "/proxies/main":
            self.now = json.loads(request.content)["name"]
            self.changes.append(("select", self.now))
            return httpx.Response(204)
        if request.method == "DELETE" and path == "/connections":
            self.changes.append(("flush", self.now))
            return httpx.Response(204)
        if request.method == "GET" and path == "/configs":
            return httpx.Response(200, json={"mode": "rule"})
        if request.method == "GET" and path == "/rules":
            from gateway.zy._mihomo.config_builder import LAN_RULES, _google_rules

            raw = [*LAN_RULES, *_google_rules("main")]
            return httpx.Response(200, json={"rules": [
                {"type": p[0], "payload": p[1], "proxy": p[2]}
                for r in raw for p in [r.split(",")]
            ]})
        if request.method == "GET" and path in {"/version", "/connections"}:
            return httpx.Response(200, json={})
        raise AssertionError(f"Unexpected controller request: {request.method} {path}")


@pytest.fixture
def mihomo(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MIHOMO_API_URL", "http://controller.test")
    monkeypatch.setenv("MIHOMO_SECRET", "test-only")
    monkeypatch.delenv("GATEWAY_PEER_URL", raising=False)
    store = db.ZyStore(tmp_path / "sticky.db", data_dir=tmp_path)
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    monkeypatch.setattr(store.peer, "schedule_mihomo_action", Mock())
    monkeypatch.setattr(mgr, "_DELAY_CACHE", {})
    monkeypatch.setattr(mgr, "_LAST_TRAFFIC_SAMPLE", mgr._LAST_TRAFFIC_SAMPLE.copy())
    monkeypatch.setattr(mgr, "_SPEED_HISTORY", mgr._SPEED_HISTORY.copy())
    monkeypatch.setattr(mgr, "close_all_connections", AsyncMock(wraps=mgr.close_all_connections))
    controller = Controller()
    client = httpx.AsyncClient(transport=httpx.MockTransport(controller))
    monkeypatch.setattr(gw, "_client", client)
    yield controller, client, store
    asyncio.run(client.aclose())


@pytest.fixture
def verified_mihomo(mihomo):
    # An already aligned controller needs only a successful verification probe.
    core, client, store = mihomo
    store.set_settings({"mihomo_auto_failover": "0"})
    asyncio.run(mgr.maybe_run_sticky_failover(client, store))
    assert not mgr.sticky_state(store).egress_blocked
    assert not core.changes and core.probes == ["TW Fixed 1"]
    core.probes.clear()
    mgr.close_all_connections.reset_mock()
    store.set_settings({"mihomo_auto_failover": "1"})
    return mihomo


def test_proxy_disabled_still_requires_verified_egress(mihomo):
    core, client, store = mihomo
    store.set_settings({"mihomo_proxy_enabled": "0", "mihomo_auto_failover": "0"})
    assert mgr.forwarding_blocked(store)
    asyncio.run(mgr.maybe_run_sticky_failover(client, store))
    assert core.probes == ["TW Fixed 1"] and not mgr.forwarding_blocked(store)
    core.now = "HK-1"
    asyncio.run(mgr.evaluate_sticky_failover(client, store))
    assert mgr.forwarding_blocked(store)
    assert mgr.egress_gate_snapshot(store)["valid_until"] == 0


def test_admin_select_does_not_reenter_sticky_lock(mihomo, monkeypatch):
    core, _, store = mihomo
    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)

    async def select():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw.app),
                                     base_url="http://127.0.0.1:3001") as admin:
            return await asyncio.wait_for(
                admin.post(ROOT + "/select", json={"name": "TW 1", "group": "main"}), timeout=2,
            )

    response = asyncio.run(select())
    assert response.status_code == 200 and response.json()["ok"]
    assert not mgr.sticky_state(store).lock.locked()
    assert core.changes == [("flush", "TW Fixed 1"), ("select", "TW 1")]
    assert store.get_setting("mihomo_selected_node") == "TW 1"
    store.peer.schedule_mihomo_action.assert_called_once_with(
        {"op": "select", "name": "TW 1", "group": "main", "flush": True}
    )


def test_region_keywords_filter_notices_and_support_regex_fallback():
    for name in TAIWAN:
        assert mgr.match_region_keywords(name, "TW|台湾")
    for name in ("HK-1", "TW 剩余流量", "台湾 到期", "tw Expire", "TW Traffic", "TW 官网", "台湾 套餐", "TW 重置"):
        assert not mgr.match_region_keywords(name, "TW|台湾")
    for name in ("DIRECT", "REJECT", "COMPATIBLE"):
        assert not mgr.match_region_keywords(name, ".*")
    assert mgr.match_region_keywords("TW 1", r"^TW \d+$")
    assert mgr.match_region_keywords("TW 1", "[|TW")
    assert not mgr.match_region_keywords("HK-1", "[|TW")


@pytest.mark.parametrize("delay", [1, 120, 1800, 1801])
def test_healthy_sticky_node_never_flushes_even_with_faster_alternatives(verified_mihomo, delay):
    core, client, store = verified_mihomo
    store.set_settings({"mihomo_selected_node": "TW Fixed 1"})
    # A success between two timeouts must break the failure streak.
    for value in (-1, delay, -1):
        core.delays["TW Fixed 1"] = value
        result = asyncio.run(mgr.evaluate_sticky_failover(client, store))
        assert result["ok"] and not result["switched"]
        assert mgr.sticky_state(store).decision == ("grace" if value == -1 else "allow")
    assert core.probes == ["TW Fixed 1"] * 3
    assert core.changes == []
    mgr.close_all_connections.assert_not_called()
    store.peer.schedule_mihomo_action.assert_not_called()
    assert store.get_setting("mihomo_last_failover_at") == "0"


def test_failover_uses_priority_then_sticks_to_healthy_backup(verified_mihomo):
    core, client, store = verified_mihomo
    core.delays["TW Fixed 1"] = -1
    first = asyncio.run(mgr.evaluate_sticky_failover(client, store))
    assert first["ok"] and not first["switched"] and core.probes == ["TW Fixed 1"]
    assert not core.changes and mgr.sticky_state(store).decision == "grace"
    result = asyncio.run(mgr.evaluate_sticky_failover(client, store))
    assert result["ok"] and result["switched"] and result["best_node"] == "TW Fixed 2"
    assert core.probes[:2] == ["TW Fixed 1"] * 2
    assert Counter(core.probes[2:-1]) == Counter(TAIWAN[1:])
    assert core.probes[-1] == "TW Fixed 2" and core.peak > 1
    assert core.changes == [("flush", "TW Fixed 1"), ("select", "TW Fixed 2")]
    mgr.close_all_connections.assert_awaited_once_with(client)
    assert store.get_setting("mihomo_selected_node") == "TW Fixed 2"
    assert int(store.get_setting("mihomo_last_failover_at")) > 0
    assert "连续 2 次探测失败" in store.get_setting("mihomo_last_failover_reason")
    core.delays["TW Fixed 1"] = 1
    core.probes.clear()
    assert not asyncio.run(mgr.evaluate_sticky_failover(client, store))["switched"]
    assert core.probes == ["TW Fixed 2"]
    assert mgr.egress_gate_snapshot(store)["live_leaf"] == "TW Fixed 2"


def test_all_candidates_unreachable_keeps_existing_selection(verified_mihomo):
    core, client, store = verified_mihomo
    store.set_settings({"mihomo_selected_node": core.now})
    core.delays.update(dict.fromkeys(TAIWAN, -1))
    result = asyncio.run(mgr.evaluate_sticky_failover(client, store, force_failover=True))
    assert not result["switched"] and not core.changes
    assert Counter(core.probes) == Counter(TAIWAN)
    assert store.get_setting("mihomo_selected_node") == "TW Fixed 1"
    mgr.close_all_connections.assert_not_called()


def test_admin_status_manual_pin_and_forced_failover(mihomo, monkeypatch):
    core, client, store = mihomo
    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)
    with closing(TestClient(gw.app, base_url="http://127.0.0.1:3001")) as admin:
        status = admin.get(ROOT + "/status")
        assert status.status_code == 200
        policy = status.json()["sticky_policy"]
        assert policy["region_keywords"] == "TW|台湾" and policy["auto_failover"] is True
        assert policy["candidate_nodes"] == TAIWAN and policy["candidate_count"] == 3
        assert policy["sticky_node"] == "TW Fixed 1" and type(policy["sticky_delay_ms"]) is int
        assert policy["last_failover_at"] == 0 and policy["last_failover_reason"] == ""

        pin = admin.post(ROOT + "/sticky-policy", json={
            "region_keywords": "^TW (Fixed )?1$", "auto_failover": False, "sticky_node": "TW 1",
        })
        assert pin.status_code == 200 and pin.json()["ok"] and pin.json()["switched"]
        pinned = pin.json()["sticky_policy"]
        assert pinned["sticky_node"] == store.get_setting("mihomo_selected_node") == "TW 1"
        assert pinned["region_keywords"] == "^TW (Fixed )?1$" and pinned["auto_failover"] is False
        assert pinned["candidate_nodes"] == ["TW Fixed 1", "TW 1"]
        assert core.changes == [("flush", "TW Fixed 1"), ("select", "TW 1")]
        core.delays.update({"TW Fixed 1": 20, "TW Fixed 2": 5})
        asyncio.run(mgr.evaluate_sticky_failover(client, store))
        assert core.probes == ["TW 1", "TW 1"]

        forced = admin.post(ROOT + "/sticky-policy", json={"trigger_failover": True})
        assert forced.status_code == 200 and forced.json()["ok"] and forced.json()["switched"]
        latest = forced.json()["sticky_policy"]
        assert latest["sticky_node"] == "TW Fixed 1" and latest["sticky_delay_ms"] == 20
        assert latest["last_failover_at"] > 0
        assert latest["last_failover_reason"] == "管理员手动触发容灾择优"
        assert core.changes[2:] == [("flush", "TW 1"), ("select", "TW Fixed 1")]
        assert admin.get(ROOT + "/status").json()["sticky_policy"] == latest
