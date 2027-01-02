"""Offline C2 tests with real SQLite leases and in-process HTTP transports."""
import asyncio
import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from gateway import gateway as gw
from gateway.zy import db, mihomo_mgr as mgr
from gateway.zy.tests.matrix_samples import sample_capacity, verify_tw_egress
from gateway.zy._mihomo.config_builder import LAN_RULES, _google_rules


DID = "123456789012345678"
CARBON, NEON, HELIUM = "pg-gemini-4-carbon", "pg-gemini-4-neon", "pg-gemini-helium"
COUNTERS = ("upstream_total_tokens", "upstream_retries", "billed_tickets")
CHAT = "/v1/chat/completions"
META = "X-Zy-Include-Upstream-Meta"
PHYSICAL = "X-Upstream-Physical-Tokens"
RETRIES = "X-Upstream-Retry-Count"
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_NODE_ID", "local")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "test-only" * 8)
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setenv("MIHOMO_SECRET", "test-only")
    monkeypatch.setattr(mgr, "_DELAY_CACHE", {})
    result = db.ZyStore(tmp_path / "edge.db", data_dir=tmp_path)
    monkeypatch.setattr(db, "_GLOBAL_STORE", result)
    monkeypatch.setattr(gw.zy_discord_auth, "maybe_schedule_background_reverify", Mock())
    monkeypatch.setattr(gw.log_store, "record", Mock())
    monkeypatch.setattr(gw.cache_store, "take", Mock(return_value=None))
    monkeypatch.setattr(gw.cache_store, "save", Mock())
    monkeypatch.setattr(gw, "_MODELS_CACHE", {})
    monkeypatch.setattr(gw, "_MODEL_REFRESH_TASKS", {})
    monkeypatch.setattr(gw, "_shutting_down", False)
    return result


@pytest.fixture
async def offline_proxy(store):
    await verify_tw_egress(store)


@pytest.fixture
def key(store):
    _, key = store.issue_or_get_discord_key(discord_id=DID, username="member")
    sample_capacity(store)
    store.grant_direct_ticket(DID, HELIUM, 10)
    return key


@pytest.fixture
async def client(key):
    headers = {"Authorization": "Bearer " + key["key_value"], "User-Agent": "SillyTavern/1.12"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw.app),
                                 base_url="http://127.0.0.1:3001", headers=headers) as client:
        yield client


def test_existing_log_migration_and_late_settlement(store):
    log_id = store.record_log(key_id="old", key_name="member", model=HELIUM, status_code=200, duration_ms=4)
    with closing(store._connect()) as conn, conn:
        conn.execute("DROP TRIGGER request_logs_replay_billing")
        for field in COUNTERS:
            conn.execute(f"ALTER TABLE request_logs DROP COLUMN {field}")
    store._init_db()
    store._init_db()
    row, = store.query_logs()
    assert row["id"] == log_id and [row[k] for k in COUNTERS] == [0, 0, 0]
    with closing(store._connect()) as conn, conn:
        columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(request_logs)")}
        for field in COUNTERS:
            col = columns[field]
            assert (col["type"], col["notnull"], col["dflt_value"]) == ("INTEGER", 1, "0")
        conn.execute("UPDATE request_logs SET ticket_cost=2 WHERE id=?", (log_id,))
    assert store.query_logs()[0]["billed_tickets"] == 2


@pytest.mark.parametrize("status, billed", [(200, 2), (503, 0)])
async def test_physical_headers_and_admin_logs(offline_proxy, store, client, monkeypatch, status, billed):
    def reply(request):
        assert META not in request.headers and PHYSICAL not in request.headers
        payload = {"choices": [{"message": {"content": "Hi"}}], "usage": {"total_tokens": 100001}}
        if status != 200:
            payload = {"error": {"message": "unavailable"}}
        return httpx.Response(status, json=payload, headers={PHYSICAL: "400002", RETRIES: "3"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as upstream:
        monkeypatch.setattr(gw, "_client", upstream)
        result = await client.post(CHAT, headers={META: "1", PHYSICAL: "99"}, json={
            "model": HELIUM, "messages": [{"role": "user", "content": "Explain solar eclipses."}],
        })
    assert result.status_code == status
    assert PHYSICAL not in result.headers and RETRIES not in result.headers
    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)
    logs = await client.get("/__zy/admin/logs")
    assert logs.status_code == 200
    row, = logs.json()["items"]
    assert [row[k] for k in COUNTERS] == [400002, 3, billed]
    assert row["ticket_cost"] == billed
    assert row["total_tokens"] == (100001 if billed else 0)


class SplitStream(httpx.AsyncByteStream):
    def __init__(self, payload):
        self.payload = payload

    async def __aiter__(self):
        for byte in self.payload:
            yield bytes([byte])


@pytest.mark.parametrize("output, error, billed", [(True, False, 1), (False, True, 0), (True, True, 1)])
async def test_split_sse_accounting(offline_proxy, store, client, monkeypatch, output, error, billed):
    public = b": ping\n\n"
    if output:
        public += b'data: {"choices":[{"delta":{"content":"Hi : zy-upstream-meta"}}]}\n\n'
    if error:
        public += b'data: {"error":{"message":"unavailable","code":503}}\n\n'
    done = b"data: [DONE]\n\n"
    meta = b': zy-upstream-meta {"physical_tokens":210312,"retries":2}\r\n\r\n'

    def reply(request):
        assert request.headers.get_list(META) == ["1"]
        stream = SplitStream(public + done + meta + b": zy-upstream-meta invalid\n\n")
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as upstream:
        monkeypatch.setattr(gw, "_client", upstream)
        result = await client.post(CHAT, headers={META: "0"}, json={
            "model": HELIUM, "stream": True, "messages": [{"role": "user", "content": "Explain solar eclipses."}],
        })
    assert result.content == public + done
    row, = store.query_logs(include_payload=True)
    assert [row[k] for k in COUNTERS] == [210312, 2, billed]
    assert row["ticket_cost"] == billed and row["total_tokens"] != 210312
    assert "physical_tokens" not in (row["response_payload"] or "")


@pytest.mark.parametrize("path", ["/v1/models", "/v1beta/models"])
async def test_instant_snapshot_single_flight_and_local_policy(store, key, client, monkeypatch, path):
    assert mgr.sticky_state(store).egress_blocked
    started, release = asyncio.Event(), asyncio.Event()
    calls = []
    beta = path.startswith("/v1beta")

    async def reply(request):
        calls.append(request)
        started.set()
        await release.wait()
        if len(calls) > 1:
            return httpx.Response(503)
        ids = [NEON, HELIUM, HELIUM, HELIUM + "-high", "pg-gemini-3.1-pro-preview"]
        return httpx.Response(200, json=(
            {"models": [{"name": "models/" + mid, "version": "hot"} for mid in ids]} if beta
            else {"data": [{"id": mid, "owned_by": "google"} for mid in ids]}
        ))

    async def listed():
        result = await asyncio.wait_for(client.get(path), timeout=0.2)
        assert result.status_code == 200
        if beta:
            return [m["name"].removeprefix("models/") for m in result.json()["models"]]
        return [m["id"] for m in result.json()["data"]]

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as upstream:
        monkeypatch.setattr(gw, "_client", upstream)
        denied = await client.get(path, headers={"Authorization": "Bearer invalid"})
        assert denied.status_code == 401 and not gw._MODEL_REFRESH_TASKS
        try:
            assert await listed() == [HELIUM, CARBON, NEON]
            await asyncio.wait_for(started.wait(), timeout=0.5)
            store.update_key(key["id"], {"allowed_models": [NEON]})
            assert await listed() == [NEON]
            assert len(calls) == 1 and calls[0].url.path == path
            assert key["key_value"] not in calls[0].headers.get("authorization", "")
        finally:
            release.set()
            await asyncio.gather(*gw._MODEL_REFRESH_TASKS.values())
        assert await listed() == [NEON]
        store.update_key(key["id"], {"allowed_models": []})
        assert await listed() == [HELIUM, NEON]
        gw._MODELS_CACHE[path.lstrip("/") + ":refresh"] = 0
        assert await listed() == [HELIUM, NEON]
        await asyncio.gather(*gw._MODEL_REFRESH_TASKS.values())
        assert len(calls) == 2 and await listed() == [HELIUM, NEON]
        store.update_key(key["id"], {"enabled": False})
        assert (await client.get(path)).status_code == 403


async def test_gemini_stream_http_error_refunds_but_records_headers(offline_proxy, store, client, monkeypatch):
    def reply(request):
        assert request.headers[META] == "1"
        return httpx.Response(503, headers={PHYSICAL: "8400", RETRIES: "1"},
                              json={"error": {"message": "unavailable"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as upstream:
        monkeypatch.setattr(gw, "_client", upstream)
        result = await client.post(f"/v1beta/models/{HELIUM}:streamGenerateContent", json={
            "contents": [{"role": "user", "parts": [{"text": "Explain solar eclipses."}]}],
        })
    assert result.status_code == 503 and PHYSICAL not in result.headers
    row, = store.query_logs()
    assert row["protocol"] == "gemini" and [row[k] for k in COUNTERS] == [8400, 1, 0]


@pytest.mark.parametrize("taiwan", [True, False])
def test_taiwan_rules_precede_overrides_and_remove_dynamic_sources(store, taiwan):
    nodes = ["Auto US Fixed IP", "NETWORK US", "TW 流量到期"]
    allowed = ["TW Fixed 1", "TW 2"] if taiwan else []
    source = {
        "proxies": [{"name": name, "type": "ss", "server": "example.test"} for name in nodes + allowed],
        "proxy-groups": [
            {"name": "Proxy", "type": "select", "proxies": ["Google", "DIRECT"]},
            {"name": "Google", "type": "select", "proxies": nodes},
            *[{"name": name, "type": kind, "use": ["remote"], "include-all": True, "filter": "US"}
              for name, kind in (("AI Studio", "fallback"), ("Gemini", "url-test"))],
            {"name": "Music", "type": "fallback", "proxies": nodes},
        ],
        "rules": ["MATCH,Auto US Fixed IP"],
    }
    override = "DOMAIN-SUFFIX,google.com,Auto US Fixed IP"
    cfg, _ = mgr.build_safe_mihomo_config(mgr.yaml.safe_dump(source), override_rules=[override])
    rules = cfg["rules"]
    assert all(r.endswith(",DIRECT,no-resolve") for r in rules[:4])
    locked = rules[4:rules.index(override)]
    target = "Proxy" if taiwan else "REJECT"
    for domain in ("google.com", "makersuite.google.com", "aistudio.google.com", "googleapis.com"):
        assert f"DOMAIN-SUFFIX,{domain},{target}" in locked
    for group in cfg["proxy-groups"]:
        if group["name"] == "Music":
            assert group["proxies"] == nodes
        else:
            assert group["proxies"] == (allowed or ["REJECT"])
            assert not {"use", "include-all", "filter"}.intersection(group)


def selector(now, *choices):
    return {"type": "Selector", "now": now, "all": list(choices)}


class Controller:
    def __init__(self):
        self.proxies = {
            "Proxy": selector("US", "US", "TW Auto", "TW 2", "TW Fixed 1"),
            "Google": selector("US", "US", "Proxy", "TW 2", "TW Fixed 1"),
            "AI": selector("US", "US", "Mixed", "TW Fixed 1", "TW 2"),
            "Gemini": selector("US", "US", "TW Auto", "TW Fixed 1", "TW 2"),
            "TW Fixed 1": {"type": "Shadowsocks"},
            "TW 2": {"type": "Shadowsocks"},
            "TW Auto": {"type": "URLTest", "all": ["TW Fixed 1", "TW 2"], "now": "TW 2"},
            "Mixed": {"type": "Fallback", "all": ["US", "TW 2"], "now": "US"},
            "Other": selector("US", "US", "Mixed"),
        }
        self.probes, self.changes = [], []
        self.rules = [*LAN_RULES, *_google_rules("Proxy")]

    def __call__(self, request):
        path = request.url.path
        if request.method == "GET" and path == "/proxies":
            return httpx.Response(200, json={"proxies": self.proxies})
        if request.method == "GET" and path == "/rules":
            rules = []
            for raw in self.rules:
                kind, payload, target, *_ = raw.split(",")
                rules.append({"type": kind.title().replace("-", ""), "payload": payload, "proxy": target})
            return httpx.Response(200, json={"rules": rules})
        if request.method == "GET" and path == "/configs":
            return httpx.Response(200, json={"mode": "rule"})
        if request.method == "GET" and path.endswith("/delay"):
            node = path.split("/")[2]
            self.probes.append(node)
            return httpx.Response(200, json={"delay": {"TW Fixed 1": 80, "TW 2": 10}[node]})
        if request.method == "PUT":
            group = path.removeprefix("/proxies/")
            node = json.loads(request.content)["name"]
            assert node in self.proxies[group]["all"]
            self.proxies[group]["now"] = node
            self.changes.append((group, node))
        elif request.method == "DELETE" and path == "/connections":
            self.changes.append("flush")
        else:
            raise AssertionError(path)
        return httpx.Response(204)


@pytest.mark.parametrize("manual", [True, False])
async def test_direct_leaf_lock_and_recovery_after_drift(store, manual):
    core = Controller()
    store.set_settings({"mihomo_region_allow_keywords": ".*"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        for foreign in ("US", "DIRECT", "TW Auto", "TW-missing", "TW 4", "JP"):
            assert not (await mgr.select_mihomo_node(client, foreign, group_name="AI"))[0]
        assert not core.changes
        target = "TW 2" if manual else "TW Fixed 1"
        if manual:
            assert (await mgr.select_mihomo_node(client, target, group_name="Google"))[0]
            store.set_settings({"mihomo_selected_node": target})
        else:
            result = await mgr.evaluate_sticky_failover(client, store)
            assert result["ok"] and result["best_node"] == target
            assert set(core.probes[:-1]) == {"TW Fixed 1", "TW 2"}
        assert core.probes[-1] == target
        assert core.changes[0] == "flush"
        assert dict(core.changes[1:]) == dict.fromkeys(("Proxy", "Google", "AI", "Gemini"), target)
        core.changes.clear()
        core.proxies["Google"]["now"] = "US"
        assert not (await mgr.evaluate_sticky_failover(client, store))["ok"]
        assert mgr.forwarding_blocked(store) and core.changes == ["flush"]
        core.changes.clear()
        assert (await mgr.evaluate_sticky_failover(client, store))["switched"]
        assert core.changes == ["flush", ("Google", target)]
        assert not mgr.forwarding_blocked(store)
        core.changes.clear()
        assert not (await mgr.evaluate_sticky_failover(client, store))["switched"]
        assert not core.changes


async def test_no_taiwan_refuses_and_blocks_even_with_wide_region(store):
    core = Controller()
    core.proxies = {"Proxy": selector("US", "US", "REJECT"), "Google": selector("US", "US", "Proxy", "REJECT")}
    store.set_settings({"mihomo_region_allow_keywords": "US|.*"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        assert not (await mgr.select_mihomo_node(client, "US"))[0]
        result = await mgr.evaluate_sticky_failover(client, store, force_failover=True)
    assert not result["ok"] and not result["switched"] and not core.probes
    assert core.changes == ["flush", ("Proxy", "REJECT"), ("Google", "REJECT")]
    assert mgr.forwarding_blocked(store) and mgr.egress_gate_snapshot(store)["live_leaf"] == "REJECT"


async def test_profile_replay_and_mode_switch_cannot_restore_us(store):
    core = Controller()
    core.proxies["GLOBAL"] = selector("US", "US", "Proxy")
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        assert not (await mgr.set_outbound_mode(client, "direct"))[0]
        assert not (await mgr.set_outbound_mode(client, "global"))[0]
        saved = {"Proxy": "TW 2", "Google": "US", "GLOBAL": "US"}
        assert (await mgr._apply_selected_map(client, saved))[0]
    assert all(core.proxies[group]["now"] == "TW 2" for group in ("Proxy", "Google", "AI", "Gemini"))
    assert core.changes[0] == "flush" and not mgr.forwarding_blocked(store)


@pytest.mark.parametrize("fault", ["reload", "offline", "discovery", "unsafe", "flush"])
async def test_profile_reload_blocks_generation_on_unverified_exit(store, client, monkeypatch, fault):
    core = Controller()
    state = mgr.sticky_state(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
        assert (await mgr.select_mihomo_node(controller, "TW Fixed 1"))[0]
    assert not state.egress_blocked
    if fault == "unsafe":
        core.proxies = {"Proxy": selector("US", "US")}
    observed = []

    def reload(request):
        observed.append((request.method, request.url.path, state.egress_blocked))
        if request.url.path == "/configs" and request.method == "PUT":
            if fault == "offline":
                raise httpx.ConnectError("offline")
            return httpx.Response(500 if fault == "reload" else 204)
        if fault == "discovery" and request.url.path == "/proxies":
            return httpx.Response(503)
        if fault == "flush" and request.method == "DELETE":
            return httpx.Response(503)
        return core(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reload)) as controller:
        profile = "proxies: [{name: TW Fixed 1, type: ss, server: example.test}]"
        result = await mgr.save_yaml_profile(controller, profile, activate=True)
    assert state.egress_blocked and state.config_block_reason
    assert not result["reloaded"] and result["reload_message"]
    assert observed[0][:2] == observed[-1][:2] == ("DELETE", "/connections")
    if fault != "flush":
        assert observed[1][:2] == ("PUT", "/configs")
    assert all(blocked for _, _, blocked in observed)
    upstream = Mock()
    monkeypatch.setattr(gw, "_client", upstream)
    response = await client.post(CHAT, json={"model": HELIUM, "messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 503 and response.json()["error"]["type"] == "egress_blocked"
    assert not upstream.mock_calls


async def test_config_write_failure_survives_selector_repair(store, monkeypatch):
    core = Controller()
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
        with monkeypatch.context() as patch:
            patch.setattr(mgr.yaml, "safe_dump", Mock(side_effect=OSError("disk full")))
            with pytest.raises(OSError, match="disk full"):
                await mgr._write_and_reload_config(controller, {"mode": "rule"}, [])
        assert not (await mgr.select_mihomo_node(controller, "TW Fixed 1"))[0]
        state = mgr.sticky_state(store)
        assert state.egress_blocked and state.config_block_reason


async def test_manual_selection_waits_for_profile_reload_before_verification(store):
    core = Controller()
    requests = []
    selection = None

    async def overlap(request):
        nonlocal selection
        requests.append((request.method, request.url.path))
        if request.url.path == "/configs" and request.method == "PUT":
            if selection is not None:
                return httpx.Response(204)
            selection = asyncio.create_task(mgr.select_mihomo_node(controller, "TW Fixed 1"))
            await asyncio.sleep(0)
            return httpx.Response(503)
        return core(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(overlap)) as controller:
        result = await mgr._write_and_reload_config(controller, {"mode": "rule"}, [])
        assert not result["reloaded"] and mgr.sticky_state(store).egress_blocked
        assert not (await selection)[0]
        assert requests[:4] == [("DELETE", "/connections"), ("PUT", "/configs"),
                                ("DELETE", "/connections"), ("GET", "/proxies")]
        state = mgr.sticky_state(store)
        assert core.changes == ["flush", "flush"] and state.egress_blocked
        assert "503" in state.config_block_reason
        assert not (await mgr.evaluate_sticky_failover(controller, store))["ok"]
        assert state.egress_blocked and state.config_block_reason
        assert json.loads((mgr.mihomo_dir() / "egress_gate.json").read_bytes())["blocked"]
        safe, names = mgr.build_safe_mihomo_config(
            "proxies: [{name: TW Fixed 1, type: ss, server: example.test}]\n"
            "proxy-groups: [{name: Proxy, type: select, proxies: [TW Fixed 1]}]"
        )
        result = await mgr._write_and_reload_config(controller, safe, names)
        assert result["reloaded"] and not state.egress_blocked and not state.config_block_reason
        assert core.changes.count("flush") == 4


@pytest.mark.parametrize("upgraded", [False, True], ids=["fresh-db", "upgraded-db"])
async def test_sticky_startup_blocks_until_first_tick_verifies_exit(store, tmp_path, client, monkeypatch, upgraded):
    assert "mihomo_sticky_enabled" not in store.get_all_settings()
    restarted = store
    if upgraded:
        store.set_settings({"mihomo_auto_failover": "0", "mihomo_sticky_enabled": "0"})
        with closing(store._connect()) as conn, conn:
            conn.execute("DELETE FROM system_settings WHERE key='mihomo_proxy_enabled'")
        restarted = db.ZyStore(tmp_path / "edge.db", data_dir=tmp_path)
    assert restarted.get_setting("mihomo_proxy_enabled") == "1"
    monkeypatch.setattr(db, "_GLOBAL_STORE", restarted)
    body = {"model": HELIUM, "messages": [{"role": "user", "content": "Hi"}]}
    upstream = Mock(return_value=httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]}))
    core = Controller()
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as generation:
        monkeypatch.setattr(gw, "_client", generation)
        response = await client.post(CHAT, json=body)
        assert response.status_code == 503 and response.json()["error"]["type"] == "egress_blocked"
        for prefix in ("/v1beta", "/v1/v1beta"):
            response = await client.post(f"{prefix}/models/{HELIUM}:countTokens", json={"contents": []})
            assert response.status_code == 503 and response.json()["error"]["type"] == "egress_blocked"
        assert not upstream.called and mgr.sticky_state(restarted).egress_blocked
        gate = tmp_path / "mihomo" / "egress_gate.json"
        mirror = tmp_path / "aistudio" / "mihomo" / gate.name
        assert json.loads(gate.read_bytes())["blocked"] and not mirror.exists()

        # Stop at the first service poll, before any sleep or real network activity.
        monkeypatch.setattr(gw.vps_monitor, "check_services_health", AsyncMock(side_effect=asyncio.CancelledError))
        async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
            monkeypatch.setattr(gw, "_client", controller)
            with pytest.raises(asyncio.CancelledError):
                await gw._lottery_background_loop()
        assert core.proxies["Proxy"]["now"] == "TW Fixed 1" and core.changes[0] == "flush"
        assert not mgr.sticky_state(restarted).egress_blocked
        assert not json.loads(gate.read_bytes())["blocked"] and not mirror.exists()
        monkeypatch.setattr(gw, "_client", generation)
        assert (await client.post(CHAT, json=body)).status_code == 200
        upstream.assert_called_once()


@pytest.mark.parametrize("compose", [False, True])
async def test_api_reads_published_gate_and_fails_closed(store, tmp_path, monkeypatch, compose):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "aistudio-api" / "src"))
    from aistudio_api.domain.errors import RequestError
    from aistudio_api.infrastructure.gateway import egress_gate

    if compose:
        monkeypatch.setattr(mgr, "get_data_dir", lambda: tmp_path)
        monkeypatch.delenv("EGG_DATA_DIR")
        monkeypatch.setenv("AISTUDIO_DATA_DIR", str(tmp_path / "aistudio"))
        monkeypatch.setenv("GATEWAY_PORT", "3001")
    clock = SimpleNamespace(now=1000.0)
    fake_time = SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now)
    monkeypatch.setattr(mgr, "time", fake_time)
    monkeypatch.setattr(egress_gate, "time", fake_time)
    assert egress_gate.egress_blocked()
    state = mgr.sticky_state(store)
    with pytest.raises(RequestError, match="egress_blocked") as denied:
        egress_gate.require_egress()
    assert denied.value.status == 503
    async with httpx.AsyncClient(transport=httpx.MockTransport(Controller())) as controller:
        await mgr.maybe_run_sticky_failover(controller, store)
    egress_gate.require_egress()
    gate = tmp_path / "mihomo" / "egress_gate.json"
    published = json.loads(gate.read_bytes())
    assert published["decision"] == "allow" and published["publisher_epoch"] == state.publisher_epoch
    for clock.now in (1030.0, 1100.0, 1120.0):
        assert state.transient_failure("probe timeout")
        grace = json.loads(gate.read_bytes())
        assert grace["decision"] == "grace" and grace["revision"] > published["revision"]
        assert grace["last_verified_at"] == 1000.0 and grace["valid_until"] == 1120.0
        assert not mgr.forwarding_blocked(store) and not egress_gate.egress_blocked()
        published = grace
    clock.now = 1120.001
    assert egress_gate.egress_blocked() and mgr.forwarding_blocked(store)
    assert json.loads(gate.read_bytes())["decision"] == "block"
    await verify_tw_egress(store)
    state.set_config_block("reload failed")
    state.set_egress_block("")
    assert egress_gate.egress_blocked()
    restarted = db.ZyStore(store.db_path, data_dir=tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(Controller())) as controller:
        await mgr.maybe_run_sticky_failover(controller, restarted)
    assert mgr.sticky_state(restarted).config_block_reason and egress_gate.egress_blocked()
    assert not (tmp_path / "aistudio" / "mihomo" / gate.name).exists()
    gate.unlink()
    assert egress_gate.egress_blocked()
    for invalid in (b"{", b"null", b'{"blocked":false,"updated_at":1}', b'{"blocked":0}'):
        gate.write_bytes(invalid)
        assert egress_gate.egress_blocked()


async def test_failed_taiwan_probes_block_foreign_exit(store, monkeypatch):
    core = Controller()

    async def offline(client, *, node_names, **kwargs):
        assert set(node_names) == {"TW Fixed 1", "TW 2"}
        return dict.fromkeys(node_names, -1)

    monkeypatch.setattr(mgr, "test_nodes_delay", offline)
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        result = await mgr.evaluate_sticky_failover(client, store)
    assert not result["ok"] and not result["switched"]
    assert not store.get_setting("mihomo_selected_node", "")
    assert mgr.forwarding_blocked(store) and mgr.egress_gate_snapshot(store)["decision"] == "block"


@pytest.mark.parametrize("offline", [False, True])
async def test_foreign_exit_without_effective_reject_blocks_until_verified(store, client, monkeypatch, offline):
    core = Controller()
    core.proxies = {"Proxy": selector("US", "US"), "Other": selector("US", "US", "REJECT")}
    if offline:
        core.proxies["TW Fixed 1"] = {"type": "Shadowsocks"}
        core.proxies["Proxy"]["all"].append("TW Fixed 1")
        store.set_settings({"mihomo_selected_node": "TW Fixed 1"})

        async def timeout(*args, **kwargs):
            return {"TW Fixed 1": -1}

        monkeypatch.setattr(mgr, "test_nodes_delay", timeout)
    state = mgr.sticky_state(store)
    assert state.egress_blocked
    upstream = Mock()
    monkeypatch.setattr(gw, "_client", upstream)
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
        result = await mgr.evaluate_sticky_failover(controller, store)
        assert not result["ok"] and state.egress_blocked and state.egress_block_reason
        assert core.changes == ([] if offline else ["flush"])
        store.set_settings({"mihomo_proxy_enabled": "0"})
        await mgr.evaluate_sticky_failover(controller, store)
        assert state.egress_blocked
        for path, body in [
            (CHAT, {"model": HELIUM, "messages": [{"role": "user", "content": "Hi"}]}),
            (f"/v1beta/models/{HELIUM}:streamGenerateContent", {"contents": [{"parts": [{"text": "Hi"}]}]}),
        ]:
            response = await client.post(path, json=body)
            assert response.status_code == 503 and response.json()["error"]["type"] == "egress_blocked"
        assert not upstream.mock_calls
        with closing(store._connect()) as conn:
            assert not conn.execute("SELECT 1 FROM quota_grant_leases").fetchone()
        store.set_settings({"mihomo_proxy_enabled": "1"})
        core.proxies["Proxy"]["all"] = ["US", "REJECT"]
        await mgr.evaluate_sticky_failover(controller, store)
        assert core.proxies["Proxy"]["now"] == "REJECT"
        assert core.changes[-2:] == ["flush", ("Proxy", "REJECT")]
        assert state.egress_blocked and state.egress_block_reason


@pytest.mark.parametrize("fault", ["read", "write", "ignored", "flush", "reject"])
async def test_failed_controller_lock_requires_verified_recovery(store, fault):
    core = Controller()
    state = mgr.sticky_state(store)
    if fault == "reject":
        core.proxies = {"Proxy": selector("US", "US", "REJECT")}

    def broken(request):
        if fault == "read" and request.method == "GET":
            raise httpx.ConnectError("controller offline")
        if request.method == "PUT" and request.url.path in ("/proxies/Google", "/proxies/Proxy"):
            if fault in ("write", "reject"):
                return httpx.Response(500)
            if fault == "ignored":
                return httpx.Response(204)
        if request.method == "DELETE":
            assert state.egress_blocked
            if fault == "flush":
                core.changes.append("flush")
                return httpx.Response(503)
        return core(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as controller:
        result = await mgr.evaluate_sticky_failover(controller, store)
    assert not result["ok"] and state.egress_blocked and state.egress_block_reason
    assert core.changes[0] == core.changes[-1] == "flush"
    assert core.changes.count("flush") == (1 if fault in ("read", "flush") else 2)
    assert not store.get_setting("mihomo_selected_node", "")
    if fault == "reject":
        core.proxies = Controller().proxies
    core.changes.clear()
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
        assert (await mgr.evaluate_sticky_failover(controller, store))["ok"]
    assert not state.egress_blocked and not state.egress_block_reason
    assert core.proxies["Proxy"]["now"] == "TW Fixed 1" and core.changes[0] == "flush"


async def test_manual_partial_lock_failure_blocks_until_all_selectors_verified(store):
    core = Controller()
    state = mgr.sticky_state(store)

    def partial(request):
        if request.method == "PUT" and request.url.path == "/proxies/Google":
            return httpx.Response(500)
        return core(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(partial)) as controller:
        assert not (await mgr.select_mihomo_node(controller, "TW 2"))[0]
    assert core.proxies["Proxy"]["now"] == "TW 2" and core.proxies["Google"]["now"] == "US"
    assert state.egress_blocked and "Google" in state.egress_block_reason
    assert core.changes[-1] == "flush"
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
        assert (await mgr.select_mihomo_node(controller, "TW 2"))[0]
    assert core.proxies["Google"]["now"] == "TW 2"
    assert not state.egress_blocked and not state.egress_block_reason


@pytest.mark.parametrize("stream", [False, True])
async def test_egress_trip_during_reservation_releases_without_forwarding(offline_proxy, store, client, monkeypatch, stream):
    reserve = store.peer.reserve_request

    async def trip(*args, **kwargs):
        decision = await reserve(*args, **kwargs)
        assert decision.allowed
        mgr.sticky_state(store).set_egress_block("出口未锁定")
        return decision

    upstream = Mock()
    monkeypatch.setattr(store.peer, "reserve_request", trip)
    monkeypatch.setattr(gw, "_client", upstream)
    result = await client.post(CHAT, json={
        "model": HELIUM, "messages": [{"role": "user", "content": "Hi"}], "stream": stream,
    })
    assert result.status_code == 503 and result.json()["error"]["type"] == "egress_blocked"
    assert not upstream.mock_calls
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT state,cost FROM quota_grant_leases").fetchone()) == ("released", 0)
        assert not conn.execute("SELECT 1 FROM upstream_attempt_events").fetchone()


@pytest.mark.parametrize("fault", ["503", "timeout", "success"])
async def test_delete_last_profile_serializes_reload_and_latches_failure(store, fault):
    state = mgr.sticky_state(store)
    mgr._save_profiles_store({"active_profile_id": "last", "profiles": [{"id": "last"}]})
    mgr._profile_yaml_path("last").write_text("old", encoding="utf-8")
    core = Controller()
    observed = []

    def delete(request):
        if request.method == "PUT" and request.url.path == "/configs":
            observed.append((state.lock.locked(), state.egress_blocked, bool(state.config_block_reason)))
            if fault == "timeout":
                raise httpx.ReadTimeout("controller timed out")
            if fault == "503":
                return httpx.Response(503)
            core.rules = _google_rules("REJECT")
            return httpx.Response(204)
        return core(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(delete)) as controller:
        async with state.lock:
            deletion = asyncio.create_task(mgr.delete_profile(controller, "last"))
            await asyncio.sleep(0)
            assert not deletion.done() and mgr._profile_yaml_path("last").is_file()
        result = await deletion
        assert observed == [(True, True, True)]
        assert core.changes == ["flush"] * (1 if fault == "success" else 2)
        if fault == "success":
            assert result["ok"] and result["reloaded"] and not state.config_block_reason
            assert state.egress_blocked
            return
        assert not result["ok"] and not result["reloaded"]
        assert ("503" if fault == "503" else "timed out") in result["reload_message"]
        assert not (await mgr.select_mihomo_node(controller, "TW Fixed 1"))[0]
        assert state.config_block_reason and state.egress_blocked


@pytest.mark.parametrize("route,body", [
    ("sticky-policy", {"sticky_node": "TW 2"}),
    ("select", {"name": "TW 2", "group": "Proxy"}),
])
async def test_admin_pin_cannot_unblock_v304_google_routing(store, client, monkeypatch, route, body):
    core = Controller()
    core.rules.insert(0, "DOMAIN-SUFFIX,google.com,Google")
    core.proxies["Google"] = {"type": "Fallback", "now": "US", "all": ["US"]}
    state = mgr.sticky_state(store)
    assert state.egress_blocked and not state.config_block_reason
    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)
    monkeypatch.setattr(store.peer, "schedule_mihomo_action", Mock())
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as controller:
        monkeypatch.setattr(gw, "_client", controller)
        response = await client.post(f"/__zy/admin/mihomo/{route}", json=body)
        assert response.status_code == 400 and not response.json()["ok"]
        assert state.egress_blocked and state.egress_block_reason
        assert not store.get_setting("mihomo_selected_node", "")
        store.peer.schedule_mihomo_action.assert_not_called()
        denied = await client.post(CHAT, json={"model": HELIUM, "messages": [{"role": "user", "content": "Hi"}]})
        assert denied.status_code == 503 and denied.json()["error"]["type"] == "egress_blocked"


@pytest.mark.parametrize("fault", ["none", "ignored", "503", "stale-rules", "stale-fallback", "missing-config"])
async def test_upgrade_v304_foreign_google_fallback_before_allow(store, fault):
    state = mgr.sticky_state(store)
    store.set_settings({"mihomo_auto_failover": "0"})
    old = {
        "mode": "rule",
        "proxies": [{"name": name, "type": "ss", "server": "example.test"} for name in ("TW Fixed 1", "US")],
        "proxy-groups": [
            {"name": "Proxy", "type": "select", "proxies": ["TW Fixed 1"]},
            {"name": "Google", "type": "fallback", "proxies": ["US"]},
        ],
        "rules": ["DOMAIN-SUFFIX,google.com,Google", "MATCH,Proxy"],
    }
    raw = mgr.yaml.safe_dump(old)
    mgr._profile_yaml_path("legacy").write_text(raw, encoding="utf-8")
    mgr._save_profiles_store({"active_profile_id": "legacy", "profiles": [{"id": "legacy"}]})
    if fault != "missing-config":
        disk = mgr.build_safe_mihomo_config(raw)[0] if fault.startswith("stale-") else old
        mgr.mihomo_config_path().write_text(mgr.yaml.safe_dump(disk), encoding="utf-8")
    core = Controller()
    if fault != "stale-fallback":
        core.rules.insert(0, old["rules"][0])
    core.proxies = {"Proxy": selector("TW Fixed 1", "TW Fixed 1"), "TW Fixed 1": {"type": "Shadowsocks"},
                    "Google": {"type": "Fallback", "now": "US", "all": ["US"]}}
    if fault == "stale-rules":
        core.proxies["Google"] = selector("TW Fixed 1", "TW Fixed 1")
    reloads = []

    def upgrade(request):
        if request.method == "PUT" and request.url.path == "/configs":
            assert state.lock.locked() and state.egress_blocked and state.config_block_reason
            cfg = mgr.yaml.safe_load(mgr.mihomo_config_path().read_bytes())
            reloads.append(cfg)
            if fault == "503":
                return httpx.Response(503)
            if fault != "ignored":
                core.rules = cfg["rules"][:4 + len(_google_rules("Proxy"))]
            core.proxies["Google"] = selector("TW Fixed 1", "TW Fixed 1")
            return httpx.Response(204)
        return core(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(upgrade)) as controller:
        result = await mgr.evaluate_sticky_failover(controller, store)
        if fault in ("stale-rules", "stale-fallback", "missing-config"):
            assert not result["ok"] and state.egress_blocked and state.egress_block_reason
            assert not reloads and not core.probes and core.changes == ["flush"]
            return
        assert len(reloads) == 1
        assert reloads[0]["proxy-groups"][1]["proxies"] == ["TW Fixed 1"]
        assert old["rules"][0] not in reloads[0]["rules"]
        assert reloads[0]["rules"][4:4 + len(_google_rules("Proxy"))] == _google_rules("Proxy")
        if fault in ("503", "ignored"):
            assert not result["ok"] and state.egress_blocked and state.config_block_reason
        else:
            assert result["ok"] and not state.egress_blocked
            assert core.changes == ["flush", "flush"] and core.probes == ["TW Fixed 1"]
            assert (await mgr.evaluate_sticky_failover(controller, store))["ok"]
            assert len(reloads) == 1
