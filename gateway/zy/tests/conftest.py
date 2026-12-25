"""Gateway test isolation and Windows line-ending compatibility."""
import secrets
import sys

import pytest


@pytest.fixture(autouse=True)
def relay_secret(monkeypatch):
    """Exercise signed forwarding without depending on a developer's credentials."""
    monkeypatch.setenv("EGG_INTERNAL_RELAY_SECRET", secrets.token_hex(32))


if sys.platform == "win32":
    from functools import wraps
    from pathlib import Path

    from gateway.zy import web

    _read_asset = web.read_asset

    @wraps(_read_asset)
    def _windows_asset(*args, **kwargs):
        try:
            return _read_asset(*args, **kwargs)
        except ValueError as exc:
            prefix = "UI fragment must use LF line endings: "
            if not str(exc).startswith(prefix):
                raise
            path = Path(str(exc)[len(prefix):]).resolve()
            if not path.is_relative_to(Path(web.__file__).resolve().parent):
                raise
            data = path.read_bytes().replace(b"\r\n", b"\n")
            if b"\r" in data or data.startswith(b"\xef\xbb\xbf"):
                raise
            return data.decode("utf-8")

    web.read_asset = _windows_asset

    def pytest_unconfigure(config):
        if web.read_asset is _windows_asset:
            web.read_asset = _read_asset
