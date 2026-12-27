"""雲猫小锅饭 Community Portal UI (Full-screen Gate View, Discord OAuth2 verification, Meal-ticket Renewal, SillyTavern guide).

Implements docs/PORTAL_AUTH_CONTRACT.md strictly:
- Initializes via `GET /api/portal/me` inside a clean transition view (`#bootView`).
- On HTTP 401, renders the full-screen `#gateView` in-place (never redirects URL, never calls
  `/api/portal/status`, never exposes model buckets, `/v1` Base URL, or Key lookup inputs).
- On HTTP 200 (`logged_in: true`), enters `#portalView`, renders the meal-ticket (`activation`)
  renewal card, personal API Key, daily quota, and fetches `GET /api/portal/status` in parallel.
- Permanently removes the deprecated免登录查 Key (`POST /api/portal/lookup-key` -> 410 Gone).

Layout: this module is a thin facade.  The page itself is split into editable fragments
under ``gateway/zy/web/portal/`` (``styles/*.css``, ``views/*.html``, ``scripts/*.js``)
and assembled by :func:`gateway.zy.web.portal.build_portal_html`; this module only
substitutes the shared theme placeholders and exports the final ``PORTAL_HTML`` string.
"""

from __future__ import annotations

from .ui_theme import (
    ACCENT_PICKER_HTML,
    BRAND_CAT_HTML,
    FAVICON_LINK_HTML,
    PANEL_DECK_SHARED_CSS,
    PANEL_DECK_SHARED_JS,
    SLEEPY_CAT_SVG,
    THEME_BOOT_SCRIPT,
    THEME_SHARED_CSS,
    THEME_SWITCHER_HTML,
    THEME_WIDGET_JS,
    TREE_MENU_SHARED_CSS,
    TREE_MENU_SHARED_JS,
)
from .web.portal import build_portal_html

PORTAL_HTML = (
    build_portal_html()
    .replace("__FAVICON_LINK_HTML__", FAVICON_LINK_HTML)
    .replace("__BRAND_CAT_HTML__", BRAND_CAT_HTML)
    .replace("__SLEEPY_CAT_SVG__", SLEEPY_CAT_SVG)
    .replace("__THEME_BOOT_SCRIPT__", THEME_BOOT_SCRIPT)
    .replace("__THEME_SHARED_CSS__", THEME_SHARED_CSS + "\n" + TREE_MENU_SHARED_CSS + "\n" + PANEL_DECK_SHARED_CSS)
    .replace("__THEME_SWITCHER_HTML__", THEME_SWITCHER_HTML)
    .replace("__ACCENT_PICKER_HTML__", ACCENT_PICKER_HTML)
    .replace("__THEME_WIDGET_JS__", THEME_WIDGET_JS + "\n" + TREE_MENU_SHARED_JS + "\n" + PANEL_DECK_SHARED_JS)
)

__all__ = ["PORTAL_HTML"]
