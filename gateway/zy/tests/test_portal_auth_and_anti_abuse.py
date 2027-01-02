"""Comprehensive tests for Gate-First Portal, zero-Bot `guilds.members.read` role verification,
encrypted OAuth refresh_token silent re-verification, periodic lease activation, and `/v1` UA security.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from gateway.zy.tests.matrix_samples import allow_tw_egress, sample_capacity  # noqa: E402
from gateway import gateway as gw  # noqa: E402
from gateway.zy import backup_mgr, db as zy_db, discord_auth, token_crypto  # noqa: E402


class _MockDiscordAndUpstreamClient:
    """Simulates both Discord API v10 (`oauth2/token`, `/users/@me`, `/users/@me/guilds/{gid}/member`)
    and upstream OpenAI/Gemini model responses.
    """

    def __init__(self) -> None:
        self.discord_user: dict[str, Any] = {
            "id": "888000111222",
            "username": "leinai_player",
            "global_name": "类脑酒馆玩家",
            "avatar": "ab12cd34",
        }
        # guild_id -> member dict or int HTTP status
        self.guild_members: dict[str, dict[str, Any] | int] = {}
        self.token_status: int = 200
        self.refresh_status: int = 200
        self.token_counter: int = 0
        self.refresh_calls: int = 0
        self.member_calls: int = 0

    async def post(self, url: str, **kwargs) -> httpx.Response:
        if url.endswith("/oauth2/token"):
            data = kwargs.get("data") or {}
            if data.get("grant_type") == "refresh_token":
                self.refresh_calls += 1
                if self.refresh_status != 200:
                    return httpx.Response(
                        self.refresh_status,
                        json={"error": "invalid_grant"},
                        request=httpx.Request("POST", url),
                    )
                self.token_counter += 1
                return httpx.Response(
                    200,
                    json={
                        "access_token": f"acc_refreshed_{self.token_counter}",
                        "refresh_token": f"ref_rotated_{self.token_counter}",
                        "expires_in": 604800,
                        "token_type": "Bearer",
                    },
                    request=httpx.Request("POST", url),
                )
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "bad_code"}, request=httpx.Request("POST", url))
            self.token_counter += 1
            return httpx.Response(
                200,
                json={
                    "access_token": f"acc_init_{self.token_counter}",
                    "refresh_token": f"ref_init_{self.token_counter}",
                    "expires_in": 604800,
                    "token_type": "Bearer",
                },
                request=httpx.Request("POST", url),
            )
        return httpx.Response(404, request=httpx.Request("POST", url))

    async def get(self, url: str, **kwargs) -> httpx.Response:
        if url.endswith("/users/@me"):
            return httpx.Response(200, json=self.discord_user, request=httpx.Request("GET", url))
        if "/users/@me/guilds/" in url and url.endswith("/member"):
            self.member_calls += 1
            gid = url.split("/users/@me/guilds/", 1)[1].split("/member", 1)[0]
            entry = self.guild_members.get(gid, 404)
            if isinstance(entry, int):
                body = {"code": 10004, "message": "Unknown Guild"} if entry == 404 else {"message": "err"}
                return httpx.Response(entry, json=body, request=httpx.Request("GET", url))
            return httpx.Response(200, json=entry, request=httpx.Request("GET", url))
        return httpx.Response(404, request=httpx.Request("GET", url))

    async def request(self, method: str, url: str, headers: dict[str, str] | None = None, content: bytes = b"") -> httpx.Response:
        if url.endswith("/v1/models"):
            return httpx.Response(
                200,
                json={"object": "list", "data": [{"id": "gemini-4-carbon", "object": "model"}]},
                request=httpx.Request(method, url),
            )
        return httpx.Response(
            200,
            content=json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "小锅饭开饭啦"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
                }
            ).encode("utf-8"),
            headers={"content-type": "application/json"},
            request=httpx.Request(method, url),
        )

    async def aclose(self) -> None:
        return None


def test_token_crypto_aead_and_migration_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("GATEWAY_PORTAL_SECRET", raising=False)

    ct = token_crypto.encrypt_secret("discord_refresh_super_secret_123", aad="discord:1001")
    assert ct.startswith("v2:")
    assert "discord_refresh_super_secret_123" not in ct

    # Valid AAD decrypts cleanly
    assert token_crypto.decrypt_secret(ct, aad="discord:1001") == "discord_refresh_super_secret_123"
    # Cross-user AAD binding prevents swapping encrypted tokens across rows
    assert token_crypto.decrypt_secret(ct, aad="discord:9999") is None
    # Any 1-char tamper in ciphertext/tag fails HMAC verification
    tampered = ct[:-2] + ("A" if ct[-2] != "A" else "B") + ct[-1]
    assert token_crypto.decrypt_secret(tampered, aad="discord:1001") is None

    # Migration tar.gz preserves `.portal_secret` so encrypted OAuth tokens survive VPS migration!
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    store.issue_or_get_discord_key(
        discord_id="1001",
        username="mig_user",
        access_token="acc_live_xyz",
        refresh_token="ref_live_xyz",
        token_expires_at=time.time() + 3600,
    )
    tar_bytes = backup_mgr.export_migration_tar_bytes(store)

    new_vps = tmp_path / "new_vps_data"
    monkeypatch.setenv("EGG_DATA_DIR", str(new_vps))
    backup_mgr.import_migration_tar_bytes(tar_bytes)
    new_store = zy_db.ZyStore(new_vps / "gateway" / "egg_relay.db")
    toks = new_store.get_discord_oauth_tokens("1001")
    assert toks["access_token"] == "acc_live_xyz"
    assert toks["refresh_token"] == "ref_live_xyz"


def test_oauth_guilds_members_read_roles_single_use_state_and_tier_mapping(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    discord_auth.LOGIN_IP_LIMITER.reset()
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    store.set_settings(
        {
            "discord_client_id": "cid_leinai",
            "discord_client_secret": "csec_leinai_secret",
            "discord_allowed_guild_ids": "900100",
            "discord_guild_name": "类脑服务器",
        }
    )
    store.save_role_gate({"roles": [
        dict(role_id="role_verified", name="Verified", priority=1, access="whitelist"),
        dict(role_id="role_veteran", name="Veteran", priority=2, access="whitelist"),
        dict(role_id="role_punished", name="Punished", priority=3, access="blocked"),
    ]})
    store.upsert_tier(
        "creator",
        {
            "name": "创作者档",
            "bucket_limits": {"4C": 60, "4N": 60, "4H": 60},
            "rpm_limit": 20,
            "discord_role_id": "role_creator",
            "priority": 10,
        },
    )

    mock_http = _MockDiscordAndUpstreamClient()

    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw, "_client", mock_http)

        # 1. Login redirect uses `identify guilds.members.read` and single-use state
        r_login = client.get("/auth/discord/login?return_to=/portal", follow_redirects=False)
        assert r_login.status_code == 302
        parsed = urlparse(r_login.headers["location"])
        qs = parse_qs(parsed.query)
        assert qs["scope"] == ["identify guilds.members.read"]
        state1 = qs["state"][0]

        # 2. User not in guild -> 302 with reason=not_in_guild
        mock_http.guild_members["900100"] = 404
        r_cb_out = client.get(f"/auth/discord/callback?code=c1&state={state1}", follow_redirects=False)
        assert r_cb_out.status_code == 302
        assert "reason=not_in_guild" in r_cb_out.headers["location"]

        # 3. Replaying the exact same `state1` is blocked immediately!
        r_replay = client.get(f"/auth/discord/callback?code=c1&state={state1}", follow_redirects=False)
        assert r_replay.status_code == 302
        assert "reason=invalid_oauth_state" in r_replay.headers["location"]

        # 4. Pending screening (`pending=True`) -> rejected (`guild_pending`)
        st_pending = parse_qs(urlparse(client.get("/auth/discord/login", follow_redirects=False).headers["location"]).query)["state"][0]
        mock_http.guild_members["900100"] = {"roles": ["role_verified"], "pending": True}
        r_pend = client.get(f"/auth/discord/callback?code=c2&state={st_pending}", follow_redirects=False)
        assert "reason=guild_pending" in r_pend.headers["location"]

        # 5. Muted user (`communication_disabled_until` in future) -> rejected (`guild_muted`)
        st_mute = parse_qs(urlparse(client.get("/auth/discord/login", follow_redirects=False).headers["location"]).query)["state"][0]
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        mock_http.guild_members["900100"] = {
            "roles": ["role_verified"],
            "pending": False,
            "communication_disabled_until": future_iso,
        }
        r_mute = client.get(f"/auth/discord/callback?code=c3&state={st_mute}", follow_redirects=False)
        assert "reason=guild_muted" in r_mute.headers["location"]

        # 6. Unverified burner account (in server, but missing `role_verified`) -> rejected (`role_required`)
        st_norole = parse_qs(urlparse(client.get("/auth/discord/login", follow_redirects=False).headers["location"]).query)["state"][0]
        mock_http.guild_members["900100"] = {"roles": ["role_newbie"], "pending": False}
        r_norole = client.get(f"/auth/discord/callback?code=c4&state={st_norole}", follow_redirects=False)
        assert "reason=role_required" in r_norole.headers["location"]

        # 7. Blocked role (`role_punished`) -> rejected (`role_blocked`) even if also holding `role_verified`
        st_blk = parse_qs(urlparse(client.get("/auth/discord/login", follow_redirects=False).headers["location"]).query)["state"][0]
        mock_http.guild_members["900100"] = {"roles": ["role_verified", "role_punished"], "pending": False}
        r_blk = client.get(f"/auth/discord/callback?code=c5&state={st_blk}", follow_redirects=False)
        assert "reason=role_blocked" in r_blk.headers["location"]

        # 8. Legitimate verified member holding `role_verified` + `role_creator` -> succeeds & maps to `creator` tier!
        st_ok = parse_qs(urlparse(client.get("/auth/discord/login", follow_redirects=False).headers["location"]).query)["state"][0]
        mock_http.guild_members["900100"] = {"roles": ["role_verified", "role_creator"], "pending": False}
        r_ok = client.get(f"/auth/discord/callback?code=c6&state={st_ok}", follow_redirects=False)
        assert r_ok.status_code == 302
        assert r_ok.headers["location"] == "/portal?login=success"
        assert discord_auth.PORTAL_COOKIE_NAME in r_ok.cookies

        # Authenticated `/api/portal/me` returns 200 with creator tier, active 7-day lease, and NO token leak
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, r_ok.cookies[discord_auth.PORTAL_COOKIE_NAME])
        r_me = client.get("/api/portal/me")
        assert r_me.status_code == 200
        me_data = r_me.json()
        assert me_data["logged_in"] is True
        assert me_data["user"]["tier_id"] == "creator"
        assert me_data["activation"]["required"] is True
        assert me_data["activation"]["active"] is True
        assert me_data["activation"]["cycle_days"] == 7
        assert "refresh_token" not in json.dumps(me_data)


def test_periodic_lease_expiry_renewal_and_manual_key_exemption(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    store.set_settings({"admin_discord_id": "888001"})
    models = ["pg-gemini-4-carbon", "pg-gemini-4-neon", "pg-gemini-helium"]

    def grant_row(grant_id):
        with closing(store._connect()) as conn:
            return dict(conn.execute("SELECT * FROM quota_grants WHERE id=?", (grant_id,)).fetchone())

    with closing(TestClient(gw.app)) as client:
        monkeypatch.setattr(gw, "_client", _MockDiscordAndUpstreamClient())
        allow_tw_egress(store)
        sample_capacity(store)
        for did, path in (("70001", "/v1/chat/completions"), ("70002", "/v1/models"), ("70003", "/api/portal/me")):
            user, key = store.issue_or_get_discord_key(discord_id=did, username="member")
            assert user["activated_until"] == user["activated_at"] + 7 * 86400
            grant = store.grant_direct_ticket(did, models[0], 10, duration_minutes=60)
            before = grant_row(grant["id"])
            store.update_discord_user(did, {"penalty_stacks": 2, "revoke_lease": True})
            headers = {"Authorization": f"Bearer {key['key_value']}"}
            if path == "/api/portal/me":
                session_ver = store.get_discord_user(did)["session_ver"]
                client.cookies.set(discord_auth.PORTAL_COOKIE_NAME,
                                   discord_auth.issue_portal_session(did, session_ver=session_ver))
                response = client.get(path)
                assert response.json()["reason"] == "lease_expired"
            else:
                if path == "/v1/models":
                    response = client.get(path, headers=headers)
                else:
                    response = client.post(path, headers=headers, json={
                        "model": models[0], "messages": [{"role": "user", "content": "hello"}]})
                assert response.json()["error"]["type"] == "lease_expired"
            assert response.status_code == 401
            assert store.get_discord_user(did)["guild_status"] == "active"
            assert store.get_discord_key(did)["key_value"] == key["key_value"]
            assert grant_row(grant["id"]) == before
            assert store.get_standing(did)["penalty_stacks"] == 2
            restored, fresh = store.issue_or_get_discord_key(discord_id=did, username="member")
            assert restored["penalty_stacks"] == 2
            assert restored["activated_until"] == restored["activated_at"] + 7 * 86400
            assert (fresh["id"], fresh["key_value"]) == (key["id"], key["key_value"])
            assert store.check_non_gen_key_access(fresh)[0]
            assert grant_row(grant["id"]) == before
        assert client.post("/api/portal/activate").status_code == 410
        _, key = store.issue_or_get_discord_key(discord_id="888001", username="admin")
        store.update_discord_user("888001", {"revoke_lease": True})
        store.set_settings({"site_maintenance_closed": "1"})
        for model in models:
            result = client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key['key_value']}"},
                                 json={"model": model, "messages": [{"role": "user", "content": "hello"}]})
            assert result.status_code == 200
        assert store.get_discord_user("888001") is not None

def test_silent_refresh_token_reverification_revocation_and_fail_open(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    store.set_settings(
        {
            "discord_client_id": "cid_1",
            "discord_client_secret": "csec_1",
            "discord_allowed_guild_ids": "900100",
            "discord_reverify_hours": "24",
        }
    )

    store.save_role_gate({"roles": [
        dict(role_id="role_verified", name="Verified", priority=1, access="whitelist"),
    ]})
    mock_http = _MockDiscordAndUpstreamClient()
    mock_http.guild_members["900100"] = {"roles": ["role_verified"], "pending": False}

    # Seed user with an ALREADY EXPIRED access_token so silent reverify MUST exercise refresh_token rotation
    _, d_key = store.issue_or_get_discord_key(
        discord_id="888000111222",
        username="leinai_player",
        guild_id="900100",
        roles=["role_verified"],
        access_token="acc_expired",
        refresh_token="ref_valid_0",
        token_expires_at=time.time() - 10,
    )

    # 1. Concurrent reverify calls serialize cleanly and rotate refresh_token only once
    async def _run_concurrent_reverify() -> list[discord_auth.ReverifyOutcome]:
        # Force guild_verified_at older than 24h so non-forced calls enter verification
        with store._lock:
            c = store._connect()
            c.execute("UPDATE discord_users SET guild_verified_at = ? WHERE discord_id = '888000111222'", (time.time() - 90000,))
            c.commit()
            c.close()
        return list(
            await asyncio.gather(
                discord_auth.reverify_discord_user(client=mock_http, store=store, discord_id="888000111222", force=False),  # type: ignore[arg-type]
                discord_auth.reverify_discord_user(client=mock_http, store=store, discord_id="888000111222", force=False),  # type: ignore[arg-type]
            )
        )

    outcomes = asyncio.run(_run_concurrent_reverify())
    assert all(o.ok and o.active for o in outcomes)
    assert mock_http.refresh_calls == 1
    rotated = store.get_discord_oauth_tokens("888000111222")
    assert rotated["refresh_token"] == "ref_rotated_1"

    # 2. Transient Discord 503 outage -> Fail-Open (MUST NOT revoke legitimate user!)
    mock_http.guild_members["900100"] = 503
    out_503 = asyncio.run(
        discord_auth.reverify_discord_user(client=mock_http, store=store, discord_id="888000111222", force=True)  # type: ignore[arg-type]
    )
    assert out_503.transient_error is True
    assert out_503.active is True
    assert store.get_discord_user("888000111222")["guild_status"] == "active"  # type: ignore[index]

    # 3. User leaves 类脑 server (`404`) -> immediately revokes key AND invalidates portal cookie!
    mock_http.guild_members["900100"] = 404
    sess_before = discord_auth.issue_portal_session("888000111222", session_ver=1)
    out_left = asyncio.run(
        discord_auth.reverify_discord_user(client=mock_http, store=store, discord_id="888000111222", force=True)  # type: ignore[arg-type]
    )
    assert out_left.ok is True and out_left.active is False
    assert store.get_discord_user("888000111222") is None
    assert store.get_key_by_value(d_key["key_value"]) is None

    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw, "_client", mock_http)

        # Old portal cookie immediately gets 401
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, sess_before)
        assert client.get("/api/portal/me").status_code == 401

        # API key immediately gets 401 `guild_revoked`
        r_api = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {d_key['key_value']}"},
            json={"model": "gemini-4-carbon", "messages": [{"role": "user", "content": "still here?"}]},
        )
        assert r_api.status_code == 401
        assert r_api.json()["error"]["type"] == "guild_revoked"


def test_v1_user_agent_audit_denylist_allowlist_and_admin_security_console(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    store = zy_db.reset_store_for_test(tmp_path / "gateway" / "egg_relay.db")
    sample_capacity(store)
    did = "801001"
    _, key = store.issue_or_get_discord_key(discord_id=did, username="member")
    model = "pg-gemini-4-carbon"
    store.grant_direct_ticket(did, model, 10)
    base = time.time()
    headers = {"Authorization": f"Bearer {key['key_value']}"}
    tools = [{"type": "function", "function": {"name": "write_to_file"}}]
    harness = "<environment_details>\n# Current Workspace\nprivate-example"
    client = TestClient(gw.app)
    monkeypatch.setattr(gw, "_client", _MockDiscordAndUpstreamClient())
    assert not zy_db.inspect_coding_and_client_risk("SillyTavern", {
        "messages": [{"role": "user", "content": harness}]}).blocked
    for offset, ua, extra, count, signal in (
        (0, "Claude-Code/1", {}, 1, "ua"),
        (59, "Claude-Code/1", {}, 1, "ua"),
        (60, "SillyTavern/1.12", {"tools": tools}, 2, "tools"),
        (120, "SillyTavern/1.12", {"messages": [{"role": "developer", "content": harness}]}, 3, "harness"),
    ):
        with monkeypatch.context() as clock:
            clock.setattr(time, "time", lambda: base + offset)
            allow_tw_egress(store)
            body = {"model": model, "messages": [{"role": "user", "content": "hello"}], **extra}
            result = zy_db.inspect_coding_and_client_risk(ua, body)
            assert result.blocked and result.signal_type == signal
            response = client.post("/v1/chat/completions", headers={**headers, "User-Agent": ua}, json=body)
        assert response.status_code == 403 and response.json()["error"]["type"] == "coding_client_blocked"
        user = store.get_discord_user(did)
        assert user["code_strike_count"] == count
        assert user["last_code_strike_at"] == base + (count - 1) * 60
        assert user["user_state"] == ("banned" if count == 3 else "risk")
        assert user["last_risk_reason"] == result.risk_reason and "private-example" not in result.risk_reason
        assert user["ua_flag_count"] == 0
    assert user["ban_expires_at"] == user["banned_at"] + 7 * 86400
    assert not store.get_discord_key(did)["enabled"]
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM observed_user_agents").fetchone()[0] == 0
