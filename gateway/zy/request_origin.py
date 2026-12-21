"""Origin policy shared by the gateway and community cookie-authenticated routes."""

from urllib.parse import urlsplit

from starlette.requests import Request


def _origin_key(value: str) -> tuple[str, str, int]:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.port == 0
    ):
        raise ValueError("Invalid origin")
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _matches_expected_origin(source: str, expected: tuple[str, str, int]) -> bool:
    src_scheme, src_host, src_port = _origin_key(source)
    exp_scheme, exp_host, exp_port = expected
    if src_host != exp_host:
        return False
    if src_scheme == exp_scheme and src_port == exp_port:
        return True
    # Allow TLS-terminated upstream proxy (browser Origin is https://host:443 while
    # backend sees plain http://host:80), but NEVER allow http -> https downgrade.
    if exp_scheme == "http" and exp_port == 80 and src_scheme == "https" and src_port == 443:
        return True
    return False


def same_origin_write(request: Request, expected_origin: str) -> bool:
    if request.method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return True
    headers = request.headers
    site = headers.get("sec-fetch-site", "").strip().lower()
    if site and site not in {"same-origin", "none"}:
        return False
    try:
        expected = _origin_key(expected_origin)
        sources = headers.getlist("origin") + headers.getlist("referer")
        if sources:
            return all(_matches_expected_origin(source, expected) for source in sources)
    except ValueError:
        return False

    # Non-browser JSON clients may omit both source headers. Simple browser
    # submissions without a source must instead carry a non-simple header.
    content_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type in {"text/plain", "application/x-www-form-urlencoded", "multipart/form-data"}:
        return bool(headers.get("x-csrf-token", "").strip() or headers.get("x-requested-with", "").strip())
    return True
