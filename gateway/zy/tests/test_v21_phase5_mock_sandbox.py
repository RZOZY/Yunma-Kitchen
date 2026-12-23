"""Offline Phase 5 sandbox contracts using the isolated Phase 2 gateway fixtures."""
import base64
import json
import time
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import mock_sandbox, vps_monitor
from gateway.zy._routes.context import RouteContext
from gateway.zy.tests.test_v21_phase2_backend import (
    ADMIN, BUCKET, DID, HOST, admin, portal, sign_in, store,
)

P = "/api/portal/"
CONTROL = ADMIN + "mock-sandbox"
SCENES = ["lobby", "won", "destroyed", "banned"]
TABLES = ("discord_users", "api_keys", "request_logs", "quota_grants",
          "lottery_applications", "penalty_appeals", "system_settings")


def snapshot(store):
    with closing(store._connect()) as conn:
        return {table: [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in TABLES}


def read(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["mock_sandbox"] is True
    return data


def test_toggle(admin, store):
    guest = TestClient(gw.app, base_url="https://" + HOST, follow_redirects=False)
    for method in ("GET", "POST"):
        assert guest.request(method, CONTROL).status_code in (401, 403)
    initial = admin.get(CONTROL).json()
    assert initial == dict(ok=True, enabled=False, mock_sandbox=False, scene="lobby", scenes=SCENES)
    for body in ({"scene": "bad"}, {"enabled": 1}, {"enabled": "false"}, []):
        assert admin.post(CONTROL, json=body).status_code == 400
    assert admin.get(CONTROL).json() == initial
    assert admin.post(CONTROL, json={"enabled": True}).json()["enabled"]
    assert admin.post(CONTROL, json={"scene": "won"}).json()["scene"] == "won"
    assert read(admin, CONTROL)["scene"] == "won"
    assert admin.post(CONTROL, json={"enabled": False}).json()["enabled"] is False
    assert not store.mock_sandbox_enabled


@pytest.fixture
def preview(admin, portal, store, monkeypatch):
    store.set_settings({"admin_discord_id": DID})
    key = sign_in(store, portal)
    before = snapshot(store)
    notify = Mock()
    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    assert admin.post(CONTROL, json={"enabled": True}).json()["mock_sandbox"]
    yield key
    assert admin.post(CONTROL, json={"enabled": False}).json()["mock_sandbox"] is False
    assert snapshot(store) == before
    notify.assert_not_called()


def test_overview(preview, admin, store, monkeypatch):
    real = store.get_dashboard_summary()
    local = {"node_id": "local", "vps": {"cpu": 17}}
    matrix = {"accounts": [{"tier": "Pro"}]}
    monkeypatch.setattr(vps_monitor, "local_telemetry", Mock(return_value=local))
    monkeypatch.setattr(gw, "_client", object())
    monkeypatch.setattr(vps_monitor, "check_services_health", AsyncMock(return_value={"relay": True}))
    monkeypatch.setattr(RouteContext, "fetch_upstream_matrix", AsyncMock(return_value=matrix))
    monkeypatch.setattr(store.peer, "status", lambda: {"role": "primary"})
    data = read(admin, ADMIN + "overview")
    assert data["vps"] == local["vps"] and data["nodes"][0]["node_id"] == "local"
    assert data["services"] == {"relay": True} and data["matrix"] == matrix
    assert data["peer_sync"] == {"role": "primary"}
    assert real.keys() <= data["summary"].keys()
    assert data["summary"]["discord_users_total"] == 12 != real["discord_users_total"]


def test_members_and_lottery(preview, admin):
    path = ADMIN + "keys-overview"
    data = read(admin, path)
    users = data["discord_users"]
    assert len(users) == 12 and data["counts"] == dict(all=12, normal=7, risk=3, banned=2)
    assert all(u["avatar_url"].startswith("data:image/svg+xml;") for u in users)
    for state, count in (("normal", 7), ("risk", 3), ("banned", 2)):
        rows = read(admin, path, state=state)["discord_users"]
        assert len(rows) == count and all(u["user_state"] == state for u in rows)
        if state == "risk":
            assert all(u["penalty_stacks"] > 0 for u in rows)
        if state == "banned":
            assert all(u["ban_count"] and 0 < u["ban_expires_at"] - time.time() <= 604800 for u in rows)
    assert admin.get(path, params={"state": "invalid"}).status_code == 400
    role = users[0]["primary_role"]["role_id"]
    rows = read(admin, path, role_id=role)["discord_users"]
    assert rows and all(u["primary_role"]["role_id"] == role for u in rows)
    assert [u["discord_id"] for u in read(admin, path, q=users[0]["username"])["discord_users"]] == [users[0]["discord_id"]]
    pot = read(admin, ADMIN + "lottery/overview")
    assert len(pot["windows"]) == 4 and pot["today_applications"] and pot["today_grants"]
    assert {p["id"] for p in pot["pools"]} == {BUCKET, "pg-gemini-4-neon", "pg-gemini-3.1-pro-preview"}


def test_logs_and_security(preview, admin):
    path = ADMIN + "logs"
    data = read(admin, path)
    groups = data["daily_groups"]
    assert len(data["items"]) == 24 and len({g["pt_date"] for g in groups}) == 8
    assert all(r["pt_date"] == data["today_date"] for r in data["items"])
    day = groups[-1]["pt_date"]
    old = read(admin, path, pt_date=day, limit=3)
    assert old["daily_groups"] == groups and day != data["today_date"]
    assert len(old["items"]) == 3 and all(r["pt_date"] == day for r in old["items"])
    for param, field, value in (("model", "model", BUCKET), ("status", "status_code", 429),
                                ("member", "discord_id", data["items"][0]["discord_id"]),
                                ("search", "error_type", "forbidden")):
        rows = read(admin, path, **{param: value})["items"]
        assert rows and all(r[field] == value for r in rows)
    appeals = read(admin, ADMIN + "appeals")["items"]
    assert {a["status"] for a in appeals} == {"pending", "approved", "rejected"}
    security = read(admin, ADMIN + "model-security")
    assert len(security["flagged_users"]) == 3 and len(security["banned_users"]) == 2
    assert any(u["flagged_count"] for u in security["observed_uas"])


@pytest.mark.parametrize("legacy, entries", [
    ("", []),
    ("欢迎来到雲妈小锅饭！旧版默认公告", []),
    ("欢迎来到公益站！旧版默认公告", [{"id": "draft", "text": "Draft", "enabled": False}]),
])
def test_announcements(admin, portal, store, legacy, entries):
    store.set_settings({"site_maintenance_closed": "1", "admin_discord_id": DID, "site_tagline": "",
                        "site_announcement": legacy, "site_announcements_json": json.dumps(entries)})
    sign_in(store, portal)
    admin.post(CONTROL, json={"enabled": True})
    path = ADMIN + "announcements"
    data = read(admin, path)
    assert data["announcements"] == mock_sandbox.build_mock_announcements()
    first, face, coffee = data["announcements"]
    assert (first["mood_type"], first["mood_value"]) == ("svg", "sparkle")
    assert face["mood_type"] == "kaomoji" and face["mood_value"]
    assert (coffee["mood_type"], coffee["mood_value"]) == ("svg", "coffee")
    prefix, encoded = coffee["image_webp"].split(",", 1)
    assert prefix == "data:image/webp;base64"
    raw = base64.b64decode(encoded, validate=True)
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and len(raw) < 2048
    for endpoint in ("gate", "status"):
        result = read(portal, P + endpoint)
        assert result["maintenance_closed"] is True
        assert result["site_announcement"] == ""
        assert result["announcements"] == data["announcements"]
        assert result["active_announcement"] in data["announcements"]
        assert result["site_tagline"] == data["site_tagline"] == mock_sandbox.MOCK_TAGLINE
    assert store.get_setting("site_announcement") == legacy
    assert json.loads(store.get_setting("site_announcements_json")) == entries

    entries = [*entries, {"id": "real", "text": "News", "enabled": True}]
    store.set_settings({"site_announcements_json": json.dumps(entries)})
    assert read(admin, path)["announcements"] == store.get_announcements()
    for endpoint in ("gate", "status"):
        result = read(portal, P + endpoint)
        assert result["announcements"] == store.get_announcements(enabled_only=True)
        assert result["active_announcement"]["text"] == "News"


def test_admin_writes(preview, admin):
    for method, path in (
        ("POST", "discord-users/batch"), ("PATCH", f"discord-users/{DID}"),
        ("POST", f"discord-users/{DID}/reverify"), ("DELETE", "logs"), ("POST", "logs/clear"),
        ("POST", "appeals/1/resolve"), ("POST", "lottery/windows/1/action"),
        ("POST", "lottery/settle-now"), ("POST", "lottery/grant-direct"),
        ("POST", "lottery/bonus-window"), ("POST", f"model-security/users/{DID}/action"),
    ):
        response = admin.request(method, ADMIN + path, json={})
        assert response.status_code == 200, path
        assert response.json() == dict(ok=True, mock_sandbox=True, deleted=0, processed=1,
                                       succeeded=1, failed=0, results=[], message="假人沙盒演练成功（零写库保护中）")


def test_lobby(preview, portal):
    assert read(portal, P + "status")["buckets"]
    assert read(portal, P + "me")["user_state"] == "normal"
    assert read(portal, P + "lottery")["my_status"]["current_application"]
    arena = read(portal, P + "lottery/arena", sim_bucket=BUCKET, sim_quota=20)
    band = arena["peer_band"]
    assert band["rivals"] and all(abs(r["win_probability"] - band["my_win_probability"]) <= 10
                                  for r in band["rivals"])
    assert arena["simulation"]["valid"] and 0 <= arena["sim_win_prob_pct"] <= 100
    path = P + "records"
    assert len(read(portal, path)["records"]) >= 15
    for param, field, value in (("protocol", "protocol", "gemini"), ("model", "model", BUCKET),
                                ("q", "error_type", "forbidden"), ("status", "ok", False)):
        rows = read(portal, path, **{param: value if param != "status" else "failure"})["records"]
        assert rows and all(r[field] == value for r in rows)
    assert portal.get(path, params={"status": "bad"}).status_code == 400


def test_scenes_and_actions(preview, portal, store):
    control = P + "mock-sandbox"
    assert portal.post(control, json={"scene": "bad"}).status_code == 400
    for scene in SCENES:
        assert portal.post(control, json={"scene": scene}).json()["scene"] == scene
        me = read(portal, P + "me")
        assert me["mock_scene"] == scene
        override = SCENES[SCENES.index(scene) - 1]
        assert read(portal, P + "me", mock_scene=override)["mock_scene"] == override
        assert store.mock_portal_scene == scene
        if scene in ("won", "destroyed"):
            mine = me["lottery"]["my_status"]
            assert mine["active_grant"] and mine["latest_win_notice"]
        if scene == "destroyed":
            assert me["key"]["destroyed"] and me["key"]["key_value"] == ""
    info = me["ban_info"]
    assert me["user_state"] == "banned" and info["permanent"] is False
    assert info["ban_count"] and info["remaining_seconds"] > 0 and info["appeal_deadline_at"] > time.time()
    for action in ("appeals", "lottery/apply", "lottery/cancel", "lottery/release"):
        data = portal.post(P + action, json={}).json()
        assert data["ok"] and data["mock_sandbox"] and data["mock_scene"] == "banned"
        if action == "appeals":
            assert data["appeal_id"] == 999 and data["appeal_type"] == "ban" and data["ban_info"]
        else:
            assert data["lottery"]
    for action, scene in (("destroy-key", "destroyed"), ("regenerate-key", "won"), ("rotate-key", "won")):
        data = portal.post(P + action).json()
        assert data["mock_scene"] == store.mock_portal_scene == scene
        assert data["key"]["destroyed"] == (scene == "destroyed")
        assert store.get_discord_key(DID)["key_value"] == preview["key_value"]


def test_isolation(store, admin, portal):
    admin.post(CONTROL, json={"enabled": True})
    control = P + "mock-sandbox"
    assert portal.post(control, json={"scene": "won"}).status_code == 403
    assert portal.get(P + "me").status_code == 401
    store.set_settings({"admin_discord_id": "999001", "site_maintenance_closed": "0"})
    sign_in(store, portal)
    assert portal.post(control, json={"scene": "won"}).status_code == 403
    for closed in ("0", "1"):
        store.set_settings({"site_maintenance_closed": closed})
        for path in ("me", "status", "lottery", "lottery/arena", "records"):
            response = portal.get(P + path, params={"mock_scene": "banned"})
            assert response.status_code == (503 if closed == "1" else 200), path
            assert not response.json().get("mock_sandbox") and "mock_scene" not in response.json()
