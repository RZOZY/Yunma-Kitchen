"""Per-response CSP for trusted HTML templates."""

from __future__ import annotations

import secrets
from urllib.request import parse_http_list

from fastapi.responses import HTMLResponse

CSP_NONCE_PLACEHOLDER = "__CSP_NONCE__"


def build_csp_header(nonce: str) -> str:
    return (
        f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; script-src-attr 'none'; "
        f"style-src 'self' 'nonce-{nonce}'; style-src-attr 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def csp_html_response(
    html_template: str, *, status_code: int = 200, headers: dict[str, str] | None = None
) -> HTMLResponse:
    nonce = secrets.token_urlsafe(18)
    merged = {name.lower(): value for name, value in (headers or {}).items()}
    merged["content-security-policy"] = build_csp_header(nonce)
    directives = parse_http_list(merged.get("cache-control", "").lower())
    if "no-store" not in directives:
        merged["cache-control"] = "no-store"
    return HTMLResponse(
        html_template.replace(CSP_NONCE_PLACEHOLDER, nonce), status_code=status_code, headers=merged
    )
