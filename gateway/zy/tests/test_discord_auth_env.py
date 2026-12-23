from gateway.zy import discord_auth as auth


def test_discord_endpoint_precedence(monkeypatch):
    for key in ("ZY_DISCORD_API_BASE", "DISCORD_API_BASE", "ZY_DISCORD_OAUTH_AUTHORIZE_URL",
                "ZY_DISCORD_AUTHORIZE_URL", "DISCORD_AUTHORIZE_URL"):
        monkeypatch.delenv(key, raising=False)
    assert auth.get_discord_api_base() == "https://discord.com/api/v10"
    assert auth.get_discord_authorize_url() == "https://discord.com/oauth2/authorize"
    monkeypatch.setenv("DISCORD_API_BASE", "http://localhost/api/")
    monkeypatch.setenv("DISCORD_AUTHORIZE_URL", "http://localhost/auth")
    assert auth.get_discord_api_base() == "http://localhost/api"
    assert auth.get_discord_authorize_url() == "http://localhost/auth"
    monkeypatch.setenv("ZY_DISCORD_AUTHORIZE_URL", "http://localhost/legacy")
    assert auth.get_discord_authorize_url() == "http://localhost/legacy"
    monkeypatch.setenv("ZY_DISCORD_API_BASE", "http://localhost/v10///")
    monkeypatch.setenv("ZY_DISCORD_OAUTH_AUTHORIZE_URL", " http://localhost/login ")
    assert auth.get_discord_api_base() == "http://localhost/v10"
    assert auth.build_discord_authorize_url(
        client_id="id", redirect_uri="http://localhost", state="test"
    ).startswith("http://localhost/login?")
