"""Wave 3 gate integration tests. No live controller, network, or wall-clock waits."""
import asyncio
from functools import wraps
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import uuid

from fastapi import FastAPI
import httpx
import pytest
import yaml

from gateway.zy import db, mihomo_mgr as mgr, routes
from gateway.zy._mihomo import config_builder as builder, failover, runtime
from gateway.zy._routes import admin_mihomo


ORDER = ["TW Fixed 1", "TW Fixed 2", "TW Fixed 3", "TW 1", "TW 2", "TW 3"]
GROUPS = ("PROXY", "Google", "Gemini Chat", "AI")
FIELDS = {
    "publisher_epoch", "revision", "policy_revision", "decision", "blocked", "config_blocked",
    "reason_code", "reason", "selected_node", "live_leaf", "last_verified_at", "published_at", "valid_until",
}


def run_async(test):
    @wraps(test)
    def run(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))
    return run


def rules_for(prefix):
    return [dict(zip(("type", "payload", "proxy"), rule.split(",")[:3])) for rule in prefix]


class Controller:
    def __init__(self, root):
        self.root = root
        self.gate = root / "mihomo" / "egress_gate.json"
        self.shadow = root / "aistudio" / "mihomo" / "egress_gate.json"
        self.settings = {}
        self.store = SimpleNamespace(peer=SimpleNamespace(root=root, schedule_mihomo_action=lambda action: None),
                                     get_setting=self.settings.get, set_settings=self.settings.update)
        self.proxies = {g: {"type": "Selector", "now": ORDER[0], "all": [*reversed(ORDER), "REJECT"]}
                        for g in GROUPS}
        self.proxies.update({name: {"type": "Shadowsocks"} for name in ORDER})
        self.rules = rules_for([*builder.LAN_RULES, *builder._google_rules("PROXY")])
        self.delays = dict(zip(ORDER, [500, 450, 400, 350, 300, 1]))
        self.events = []
        self.timeout = None
        self.fail_flush = False
        self.ignore_put = False
        self.now = 1000.0
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    @property
    def state(self):
        return mgr.sticky_state(self.store)

    def read(self):
        return json.loads(self.gate.read_bytes())

    def handle(self, request):
        path = request.url.path
        self.events.append((request.method, path, self.read()["decision"]))
        if path == self.timeout:
            raise httpx.ReadTimeout(path)
        if request.method == "DELETE" and path == "/connections":
            return httpx.Response(500 if self.fail_flush else 204)
        if request.method == "PUT":
            if path == "/configs":
                return httpx.Response(204)
            group = path.removeprefix("/proxies/")
            if not self.ignore_put:
                self.proxies[group]["now"] = json.loads(request.content)["name"]
            return httpx.Response(204)
        if path.endswith("/delay"):
            delay = self.delays[path.split("/")[2]]
            if delay is None:
                raise httpx.ReadTimeout(path)
            return httpx.Response(200, json={"delay": delay})
        payload = {
            "/configs": {"mode": "rule"}, "/rules": {"rules": self.rules},
            "/proxies": {"proxies": self.proxies}, "/version": {}, "/connections": {},
        }
        return httpx.Response(200, json=payload[path])

    async def check(self, **kw):
        return await mgr.evaluate_sticky_failover(self.client, self.store, **kw)


@pytest.fixture
def ctl(monkeypatch):
    with tempfile.TemporaryDirectory() as temp:
        c = Controller(Path(temp))
        monkeypatch.setenv("EGG_DATA_DIR", temp)
        monkeypatch.setenv("MIHOMO_SECRET", "unit-test")
        monkeypatch.setattr(db, "get_store", lambda: c.store)
        monkeypatch.setattr(routes, "get_store", lambda: c.store)
        monkeypatch.setattr(mgr, "time", SimpleNamespace(time=lambda: c.now, monotonic=lambda: c.now))
        monkeypatch.setattr(mgr, "_DELAY_CACHE", {})
        monkeypatch.setattr(mgr, "_DELAY_GENERATION", 0)
        monkeypatch.setattr(mgr, "_SPEED_HISTORY", mgr.deque(maxlen=60))
        monkeypatch.setattr(mgr, "_LAST_TRAFFIC_SAMPLE", dict(mgr._LAST_TRAFFIC_SAMPLE))
        yield c
        asyncio.run(c.client.aclose())


def subscription():
    names = [*reversed(ORDER), "JP", "SG", "HK", "US", "台湾", "TW 4", "TW 1 JP"]
    return yaml.safe_dump({
        "proxies": [{"name": name, "type": "ss", "server": "example.invalid"} for name in names],
        "proxy-groups": [{"name": name, "type": kind, "include-all": True}
                         for name, kind in zip(GROUPS, ("select", "url-test", "fallback", "load-balance"))],
    })


@pytest.mark.parametrize("keywords, expected", [
    ("TW|台湾", ORDER), (".*", ORDER), ("JP|TW Fixed 2|^TW 3$", ["TW Fixed 2", "TW 3"]),
    ("US|JP|SG|HK", []), ("[|TW", []),
])
def test_exact_authorization_and_config_priority(ctl, keywords, expected):
    ctl.settings["mihomo_region_allow_keywords"] = keywords
    config, _ = mgr.build_safe_mihomo_config(subscription())
    for group in config["proxy-groups"]:
        assert group["type"] == "select"
        assert group["proxies"] == (expected or ["REJECT"])
        assert "include-all" not in group
    assert runtime.taiwan_candidates(ctl.proxies, "PROXY", keywords) == expected
    assert builder.policy_prefix(config) == config["rules"][:-1]
    for name in ("TW Fixed 10", "TW 10", "TW 3 US", "台湾 1", "🇹🇼 TW 1", "TW JP", "HK", "SG", "TW 1 "):
        assert not failover.taiwan_node(name, ".*")


@pytest.mark.parametrize("kind", ["URLTest", "Fallback", "LoadBalance", "Selector"])
def test_no_indirection_even_for_all_taiwan_group(ctl, kind):
    p = ctl.proxies
    group = p["pool"] = {"type": kind, "now": "TW 1", "all": ["TW 1"]}
    assert runtime._automatic_choices(p, group, "TW") == ()
    p["Google"].update(now="pool", all=["pool"])
    assert not runtime.selector_routes(p, "TW 1")
    assert not runtime.routes_verified(p, "PROXY", {"PROXY": ORDER[0]}, "TW")
    p["PROXY"].update(now="pool", all=["pool"])
    assert not runtime.taiwan_candidates(p, "PROXY", "TW")
    if kind != "Selector":
        assert not mgr._delay_targets(p, "pool", None)


def test_all_protected_selectors_must_share_a_real_leaf(ctl):
    p = ctl.proxies
    locked = runtime.selector_routes(p, ORDER[0])
    assert locked == dict.fromkeys(GROUPS, ORDER[0])
    assert runtime.routes_verified(p, "PROXY", locked, "TW")
    p["AI"]["now"] = "TW 1"
    assert not runtime.routes_verified(p, "PROXY", {**locked, "AI": "TW 1"}, "TW")
    del p[ORDER[0]]
    assert not runtime.selector_routes(p, ORDER[0])


def test_startup_replaces_old_allow_and_removes_shadow(ctl):
    for path in (ctl.gate, ctl.shadow):
        path.parent.mkdir(parents=True)
        path.write_text('{"decision":"allow","blocked":false}')
    ctl.settings["mihomo_proxy_enabled"] = "0"
    assert ctl.state.egress_blocked
    gate = ctl.read()
    assert set(gate) == FIELDS
    assert str(uuid.UUID(gate["publisher_epoch"])) == ctl.state.publisher_epoch
    assert gate["decision"] == "block" and gate["blocked"]
    assert gate["last_verified_at"] == gate["valid_until"] == 0
    assert not ctl.shadow.exists()
    assert mgr.forwarding_blocked(ctl.store)


def test_failed_startup_publish_removes_old_file(ctl, monkeypatch):
    ctl.gate.parent.mkdir()
    ctl.gate.write_text('{"decision":"allow"}')
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(mgr, "_write_gate", fail)
    assert mgr.forwarding_blocked(ctl.store)
    assert not ctl.gate.exists()


@run_async
async def test_reload_priority_sticky_replay_and_ordered_switch(ctl):
    for group in GROUPS:
        ctl.proxies[group]["now"] = "TW 3"
    config, names = mgr.build_safe_mihomo_config(subscription())
    result = await mgr._write_and_reload_config(ctl.client, config, names)
    assert result["ok"], result
    assert ctl.read()["live_leaf"] == ORDER[0]
    assert ctl.events.index(("DELETE", "/connections", "block")) < ctl.events.index(("PUT", "/configs", "block"))
    ctl.events.clear()
    assert (await mgr._apply_selected_map(ctl.client, {"PROXY": "TW 2"}))[0]
    flush = ctl.events.index(("DELETE", "/connections", "block"))
    writes = [i for i, event in enumerate(ctl.events) if event[0] == "PUT"]
    assert len(writes) == len(GROUPS) and flush < min(writes)
    readback = ctl.events.index(("GET", "/proxies", "block"), max(writes) + 1)
    rules = ctl.events.index(("GET", "/rules", "block"))
    probe = ctl.events.index(("GET", "/proxies/TW 2/delay", "block"))
    assert max(writes) < readback < rules < probe
    assert all(event[-1] == "block" for event in ctl.events)
    assert ctl.read()["decision"] == "allow"
    assert ctl.read()["selected_node"] == ctl.read()["live_leaf"] == "TW 2"
    assert not ctl.shadow.exists()


@run_async
async def test_reject_lock_stays_blocked(ctl):
    await ctl.check()
    routes_to_reject = runtime.selector_routes(ctl.proxies, "REJECT")
    ok, _ = await runtime.apply_routes(ctl.client, ctl.proxies, routes_to_reject, state=ctl.state)
    assert ok and ctl.state.egress_blocked and ctl.state.egress_block_reason
    assert ctl.read()["live_leaf"] == "REJECT"
    assert ctl.read()["decision"] == "block" and ctl.read()["valid_until"] == 0


@pytest.mark.parametrize("failure", ["flush", "readback", "prefix", "probe"])
@run_async
async def test_partial_switch_never_opens(ctl, failure):
    await ctl.check()
    ctl.events.clear()
    ctl.fail_flush = failure == "flush"
    ctl.ignore_put = failure == "readback"
    if failure == "prefix":
        ctl.rules.reverse()
    if failure == "probe":
        ctl.delays["TW 3"] = None
    ok, _ = await runtime.apply_routes(ctl.client, ctl.proxies, runtime.selector_routes(ctl.proxies, "TW 3"),
                                       state=ctl.state)
    assert not ok and ctl.state.egress_blocked and ctl.read()["valid_until"] == 0
    if failure == "flush":
        assert all(event[0] != "PUT" for event in ctl.events)


@run_async
async def test_failover_priority_and_healthy_backup_sticks(ctl):
    assert (await ctl.check())["ok"]
    ctl.delays[ORDER[0]] = None
    await ctl.check()
    assert ctl.read()["decision"] == "grace"
    result = await ctl.check()
    assert result["switched"] and result["best_node"] == ORDER[1]
    ctl.delays[ORDER[0]] = 1
    ctl.events.clear()
    assert not (await ctl.check())["switched"]
    assert ctl.read()["selected_node"] == ctl.settings["mihomo_selected_node"] == ORDER[1]
    assert all(event[0] == "GET" for event in ctl.events)


@pytest.mark.parametrize("failure", ["probe", "/rules", "/proxies", "/configs"])
@run_async
async def test_true_grace_window_never_renews_on_timeout(ctl, failure):
    ctl.settings.update(mihomo_proxy_enabled="0", mihomo_auto_failover="0")
    await mgr.maybe_run_sticky_failover(ctl.client, ctl.store)
    gate = ctl.read()
    assert gate["decision"] == "allow" and gate["valid_until"] == 1120.0
    assert gate["last_verified_at"] == 1000.0
    if failure == "probe":
        ctl.delays[ORDER[0]] = None
    else:
        ctl.timeout = failure
    for now in (1030, 1080.9, 1120):
        ctl.now = now
        await mgr.maybe_run_sticky_failover(ctl.client, ctl.store)
        status = mgr.egress_gate_snapshot(ctl.store)
        assert status["decision"] == "grace" and status["effective_ok"]
        assert status["published_at"] == now
        assert status["revision"] > gate["revision"]
        assert status["verified_at"] == status["last_verified_at"] == 1000.0
        assert status["valid_until"] == 1120.0
        assert status["grace_remaining_sec"] == int(1120 - now)
        assert not mgr.forwarding_blocked(ctl.store)
        gate = status
    ctl.now += 0.001
    assert mgr.forwarding_blocked(ctl.store)
    assert ctl.read()["decision"] == "block"
    await ctl.check()
    assert ctl.read()["valid_until"] == 0
    ctl.timeout = None
    ctl.delays[ORDER[0]] = 42
    await ctl.check()
    assert ctl.read()["last_verified_at"] == ctl.now


@pytest.mark.parametrize("drift", ["JP", "REJECT", "TW 2", "google", "rule", "config", "malformed", "policy"])
@run_async
async def test_drift_has_no_grace(ctl, drift):
    await ctl.check()
    ctl.delays[ORDER[0]] = None
    await ctl.check()
    assert ctl.read()["decision"] == "grace"
    if drift == "rule":
        ctl.rules[len(builder.LAN_RULES)]["proxy"] = "DIRECT"
    elif drift == "config":
        ctl.state.set_config_block("broken profile")
    elif drift == "malformed":
        mgr.mihomo_config_path().write_text("bad: [")
    elif drift == "policy":
        ctl.settings["mihomo_region_allow_keywords"] = "^TW 3$"
    else:
        if drift == "google":
            ctl.proxies["Google"]["now"] = "TW 3"
        else:
            ctl.proxies["PROXY"]["now"] = drift
        ctl.timeout = "/rules"
    await ctl.check()
    assert mgr.forwarding_blocked(ctl.store)
    gate = ctl.read()
    assert gate["decision"] == "block" and gate["blocked"] and gate["valid_until"] == 0
    assert not mgr.egress_gate_snapshot(ctl.store)["effective_ok"]


@run_async
async def test_forwarding_rechecks_epoch_and_file_each_time(ctl):
    await ctl.check()
    gate = ctl.read()
    assert not mgr.forwarding_blocked(ctl.store)
    for key, value in (("publisher_epoch", str(uuid.uuid4())), ("decision", "block"), ("config_blocked", True),
                       ("blocked", True), ("valid_until", 999), ("last_verified_at", 1001),
                       ("last_verified_at", 0), ("valid_until", float("inf"))):
        ctl.gate.write_text(json.dumps({**gate, key: value}))
        assert mgr.forwarding_blocked(ctl.store)
    ctl.gate.unlink()
    assert mgr.forwarding_blocked(ctl.store)


@run_async
async def test_admin_status_read_only_full_gate_even_when_controller_unavailable(ctl):
    deps = SimpleNamespace(require_admin_api=lambda request: None, get_http_client=lambda: ctl.client)
    app = FastAPI()
    admin_mihomo.register_routes(app.router, deps)
    assert ctl.read()["decision"] == "block"
    await ctl.check()
    ctl.delays[ORDER[0]] = None
    ctl.now += 10
    await ctl.check()
    ctl.now += 21.5
    gate = ctl.read()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url = "/__zy/admin/mihomo/status"
        response = await client.get(url)
        assert response.status_code == 200
        status = response.json()["egress_gate"]
        assert status == {**gate, "effective_ok": True, "verified_at": 1000.0, "grace_remaining_sec": 88,
                          "primary_group": "PROXY", "locked_groups": list(GROUPS), "top_google_rule_ok": True}
        deps.get_http_client = lambda: None
        response = await client.get(url)
        assert response.status_code == 503 and response.json()["egress_gate"].keys() == status.keys()
    assert gate == ctl.read()


@run_async
async def test_controller_timeout_cannot_mask_config_change(ctl):
    await ctl.check()
    ctl.timeout = "/proxies"
    mgr.mihomo_config_path().write_text("broken: [")
    await ctl.check()
    assert ctl.read()["decision"] == "block"
    assert ctl.read()["valid_until"] == 0


@run_async
async def test_google_reject_prefix_never_authorizes_a_live_tw_selector(ctl):
    config = builder.default_direct_config()
    mgr.mihomo_config_path().write_text(yaml.safe_dump(config))
    ctl.rules = rules_for(builder._google_rules("REJECT"))
    await ctl.check()
    assert ctl.read()["decision"] == "block"
    assert not any(path.endswith("/delay") for _, path, _ in ctl.events)


@run_async
async def test_bad_probe_response_is_not_a_transient_timeout(ctl):
    await ctl.check()
    ctl.delays[ORDER[0]] = "malformed"
    await ctl.check()
    assert mgr.forwarding_blocked(ctl.store)
    assert ctl.read()["decision"] == "block"


@run_async
async def test_allowlist_narrowing_invalidates_lease_and_selects_only_authorized_leaf(ctl):
    app = FastAPI()
    deps = SimpleNamespace(require_admin_api=lambda request: None, get_http_client=lambda: ctl.client)
    admin_mihomo.register_routes(app.router, deps)
    await ctl.check()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url = "/__zy/admin/mihomo/sticky-policy"
        response = await client.post(url, json={"region_keywords": "^TW 2$|JP"})
        assert response.status_code == 200
        assert mgr.forwarding_blocked(ctl.store)
        assert (await client.post(url, json={"sticky_node": "JP"})).status_code == 400
    await ctl.check()
    assert ctl.read()["selected_node"] == "TW 2"
    assert not mgr.forwarding_blocked(ctl.store)


@run_async
async def test_forwarding_503_before_reservation_when_epoch_is_stale(ctl, monkeypatch):
    from gateway._gw import proxy_keepalive as proxy

    await ctl.check()
    ctl.gate.write_text(json.dumps({**ctl.read(), "publisher_epoch": "old-process"}))
    ctl.settings["mihomo_proxy_enabled"] = "0"
    ctl.store.is_admin_discord = lambda discord_id: True

    async def verify(key):
        return {"key_id": "1", "name": "test", "discord_id": "1"}, None

    async def body():
        return b"{}"

    gateway = SimpleNamespace(
        _stats={"requests": 0}, _shutting_down=False, _fwd_headers=lambda r: {},
        _target=lambda path, request: "http://upstream/" + path,
        _parse_gemini_route=lambda path: (True, False, "model"), _host_of=lambda r: "example",
        _slug_of=lambda host: "", _quick_guard=lambda *args: None, _api_key=lambda r: "key",
        zy_db=db, _verify_any_key=verify, is_retired_ai_studio_model=lambda m: False,
        is_google_family_model=lambda m: False, _upstream_headers=lambda h, **kw: h,
        _client_ip=lambda request: "127.0.0.1", time=mgr.time, _oa_error=lambda code, msg, kind: (code, kind),
    )
    monkeypatch.setattr(proxy, "gw", lambda: gateway)
    request = SimpleNamespace(body=body, method="POST", headers={})
    assert await proxy.proxy(request, "v1beta/models/model:generateContent") == (503, "egress_blocked")


@pytest.mark.parametrize("cause", ["expired", "missing", "corrupt", "config_changed"])
@run_async
async def test_status_and_forwarding_agree_without_get_republishing(ctl, cause):
    app = FastAPI()
    deps = SimpleNamespace(require_admin_api=lambda request: None, get_http_client=lambda: ctl.client)
    admin_mihomo.register_routes(app.router, deps)
    await ctl.check()
    if cause == "expired":
        ctl.now += 120.1
    elif cause == "missing":
        ctl.gate.unlink()
    elif cause == "corrupt":
        ctl.gate.write_bytes(b"{")
    else:
        mgr.mihomo_config_path().write_text("changed: true")
    before = ctl.gate.read_bytes() if ctl.gate.exists() else None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        status = (await client.get("/__zy/admin/mihomo/status")).json()["egress_gate"]
    assert FIELDS <= status.keys()
    assert not status["effective_ok"]
    if cause != "config_changed":
        assert status["grace_remaining_sec"] == 0
    assert before == (ctl.gate.read_bytes() if ctl.gate.exists() else None)
    assert mgr.forwarding_blocked(ctl.store)
    if cause in ("expired", "config_changed"):
        assert ctl.read()["decision"] == "block"


@run_async
async def test_new_config_during_probe_invalidates_the_verification(ctl, monkeypatch):
    async def update_config(*args, **kwargs):
        mgr.mihomo_config_path().write_text("changed: true")
        return {ORDER[0]: 5}

    monkeypatch.setattr(mgr, "test_nodes_delay", update_config)
    await ctl.check()
    assert ctl.read()["decision"] == "block"
    assert ctl.read()["last_verified_at"] == 0
