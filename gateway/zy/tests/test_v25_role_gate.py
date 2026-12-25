"""Gate migration, local estimates and live Discord reviews against a temporary SQLite database."""
import asyncio
import json
import time
from contextlib import closing

import httpx
import pytest

from gateway import gateway as gw
from gateway.zy import discord_auth
from gateway.zy.tests.test_v21_phase2_backend import ADMIN, BUCKET, admin, store

PATH = ADMIN + "primary-roles"
PREVIEW = PATH + "/preview-eviction"
ENFORCE = PATH + "/enforce-eviction"


def role(i, access):
    return dict(role_id=str(i), priority=i, access=access, name=f"Group {i}")


RULE = dict(min_ranked_priority=3, roles=[
    role(1, "cosmetic"), role(2, "ranked"), role(3, "ranked"), role(4, "ranked"),
    role(5, "whitelist"), role(6, "blocked"),
])


def legacy(store, required, blocked):
    store.set_settings({
        "discord_role_gate_json": "",
        "discord_primary_roles_json": json.dumps([role(1, "normal"), role(2, "required"), role(3, "blocked")]),
        "discord_required_role_ids": required,
        "discord_blocked_role_ids": blocked,
    })
    store._init_db()


def test_migrate_union_and_restart(store, admin):
    legacy(store, "3, 4\n5", "2,5 6")
    gate = admin.get(PATH).json()
    assert gate == store.role_gate()
    assert gate["min_ranked_priority"] is None and gate["require_gate"] is False
    assert gate["roles"][:3] == [role(1, "cosmetic"), role(2, "blocked"), role(3, "blocked")]
    assert [(r["name"], r["access"]) for r in gate["roles"][3:]] == [
        ("准入组 4", "whitelist"), ("禁入组 5", "blocked"), ("禁入组 6", "blocked")]
    for key in ("discord_required_role_ids", "discord_blocked_role_ids", "discord_primary_roles_json"):
        assert store.get_setting(key) == ""
    store._init_db()
    assert gate == store.role_gate()
    for mask in range(64):
        ids = {str(i + 1) for i in range(6) if mask & (1 << i)}
        allowed = bool(ids & {"2", "3", "4", "5"}) and not ids & {"2", "3", "5", "6"}
        assert (not store.evaluate_role_gate(ids, gate)) == allowed


def test_entire_allowlist_vetoed_stays_closed(store, admin):
    legacy(store, "3,4", "2,4")
    gate = admin.get(PATH).json()
    assert gate["require_gate"] is True
    store.set_settings({"admin_discord_id": "99"})
    for did, roles, reason in [("10", [], "role_required"), ("11", ["1"], "role_required"),
                               ("12", ["2"], "role_blocked"), ("99", [], "")]:
        result = discord_auth._evaluate_member_object({"roles": roles}, guild_id="1", store=store, discord_id=did)
        assert result.reason_code == reason and result.allowed == (reason == "")
    assert admin.put(PATH, json={"roles": gate["roles"]}).json()["require_gate"] is True
    assert admin.put(PATH, json={"roles": [], "require_gate": False}).json()["require_gate"] is False


def test_gate_validation_and_priority(store, admin):
    before = admin.get(PATH).json()
    for bad in ({"roles": [role(1, "normal")]}, {"roles": [role(1, "ranked")] * 2},
                {"min_ranked_priority": True}, {"evict_non_compliant": "false"}, {"require_gate": 1}):
        assert admin.put(PATH, json={**RULE, **bad}).status_code == 400
    assert admin.post(ADMIN + "settings", json={"discord_role_gate_json": "{}"}).status_code == 400
    assert admin.get(PATH).json() == before
    gate = admin.put(PATH, json=RULE).json()
    assert gate["version"] == before["version"] + 1
    for roles, reason in [(["1"], "role_required"), (["2"], ""), (["1", "3"], ""),
                          (["4"], "role_required"), (["5"], ""), (["2", "5", "6"], "role_blocked")]:
        auth = discord_auth._evaluate_member_object({"roles": roles}, guild_id="1", store=store)
        assert auth.reason_code == store.evaluate_role_gate(roles, gate) == reason
        if roles == ["1", "3"]:
            assert auth.primary_role == {"role_id": "1", "name": "Group 1"}
    assert store.evaluate_role_gate(["2"], {**gate, "min_ranked_priority": None}) == "role_required"


def member(store, did, roles=(), token=True):
    return store.issue_or_get_discord_key(discord_id=did, username="user" + did, roles=list(roles),
                                          access_token=did if token else "", token_expires_at=time.time()+3600)


def test_preview_and_real_evictions(store, admin, monkeypatch):
    store.set_settings({"admin_discord_id": "90", "discord_allowed_guild_ids": "123"})
    for did in ("90", "91", "92"):
        member(store, did, token=False)
    store.update_discord_user("91", {"is_banned": True})
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET activated_until=1 WHERE discord_id='92'")
    member(store, "10", ["4"])  # upgraded on Discord
    _, old_key = member(store, "11", ["2"])  # lost eligibility
    member(store, "12", token=False)
    for did in ("13", "14", "15", "16", "17", "18", "19"):
        member(store, did)
    grant = store.grant_direct_ticket("11", BUCKET, 20, window_idx=1, duration_minutes=60)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET used_valid=3 WHERE id=?", (grant["id"],))
        conn.execute("""INSERT INTO lottery_applications
            (discord_id,pt_date,window_idx,bucket_id,requested_quota,status)
            VALUES ('11',?,2,?,10,'pending')""", (grant["pt_date"], BUCKET))

    class Discord:
        current = peak = 0
        calls = []

        async def get(self, url, *, headers, **kwargs):
            did = headers["Authorization"].split()[1]
            self.calls.append(did)
            self.current += 1
            self.peak = max(self.current, self.peak)
            await asyncio.sleep(0.02)
            self.current -= 1
            if did == "13":
                raise httpx.ReadTimeout("timeout")
            status = {"14": 429, "15": 503, "16": 404, "17": 401}.get(did, 200)
            roles = {"10": ["2"], "11": ["1"], "18": ["5", "6"]}.get(did, [])
            return httpx.Response(status, json={"roles": roles, "pending": did == "19"})

    client = Discord()
    monkeypatch.setattr(gw, "_client", client)
    with closing(store._connect()) as conn:
        before = conn.execute("PRAGMA data_version").fetchone()[0]
        assert admin.post(PREVIEW, json=RULE).json() == dict(
            ok=True, total_active_users=10, local_non_compliant_count=9, missing_oauth_token_count=1)
        assert conn.execute("PRAGMA data_version").fetchone()[0] == before
    assert not client.calls
    result = admin.put(PATH, json={**RULE, "evict_non_compliant": True}).json()
    assert client.peak == 6
    assert sorted(client.calls) == [str(i) for i in range(10, 20) if i != 12]
    assert result["kept_compliant"] == 1 and result["evicted_count"] == 5
    assert result["deferred_transient_count"] == 3 and result["deferred_unverified_count"] == 1
    assert store.get_discord_user("10")["roles"] == ["2"]
    for did in ("12", "13", "14", "15", "90", "91", "92"):
        assert store.get_discord_user(did)
    for did in ("11", "16", "17", "18", "19"):
        assert store.get_discord_user(did) is None
    denial = store.acquire_quota_slot(old_key["key_value"], BUCKET)
    assert (denial.status_code, denial.error_type) == (401, "guild_revoked")
    assert store.get_standing("11")["penalty_stacks"] == 0
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT status,audit_status,returned_eligible FROM quota_grants").fetchone()) == (
            "released", "exempt_returned", 17)
        assert conn.execute("SELECT status FROM lottery_applications").fetchone()[0] == "cancelled"


@pytest.mark.parametrize("changed", ["session_ver", "activated_at", "version"])
def test_stale_result_rejected_inside_delete(store, admin, monkeypatch, changed):
    member(store, "20")
    saved = admin.put(PATH, json=RULE).json()
    original = store.kick_delete

    def race(did, **kwargs):
        if changed == "version":
            store.save_role_gate({"roles": [], "min_ranked_priority": None})
        else:
            with closing(store._connect()) as conn, conn:
                conn.execute(f"UPDATE discord_users SET {changed}={changed}+1")
        return original(did, **kwargs)

    monkeypatch.setattr(store, "kick_delete", race)
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"roles": []})))
    monkeypatch.setattr(gw, "_client", client)
    result = admin.post(ENFORCE).json()
    asyncio.run(client.aclose())
    assert result["version"] == saved["version"] + 1
    assert result["deferred_stale_count"] == 1 and result["evicted_count"] == 0
    assert store.get_discord_key("20")["enabled"]
