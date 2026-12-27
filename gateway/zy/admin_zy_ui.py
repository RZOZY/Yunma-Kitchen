"""雲猫小锅饭 Unified Admin Console UI (GGGateway Accounts/Dashboard minimalist pale-teal style + 2-mode theme).

Design principles:
- Single unified console (absorbs independent upstreams CRUD; eliminates split-brain dual admin UI).
- Authentic GGGateway patterns: Pool Summary GatewayCard + PoolHealth multi-segment bar,
  AccountCard grid with Pill Switches & recessed copyable email bars, centered EmptyState,
  6px tonal badges, DotStatusText, and tabular numerals.
- Strictly 2 theme modes (`浅色` / `深色`) shared via `ui_theme.py`.

Layout: this module is a thin facade.  The console itself is split into editable fragments
under ``gateway/zy/web/admin/`` (``styles/*.css``, ``views/*.html``, ``scripts/*.js``)
and assembled by :func:`gateway.zy.web.admin.build_admin_html`; this module only
substitutes the shared theme placeholders and exports the final ``ADMIN_ZY_HTML`` string.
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
from .web.admin import build_admin_html

ADMIN_ZY_HTML = (
    build_admin_html()
    .replace("__FAVICON_LINK_HTML__", FAVICON_LINK_HTML)
    .replace("__BRAND_CAT_HTML__", BRAND_CAT_HTML)
    .replace("__SLEEPY_CAT_SVG__", SLEEPY_CAT_SVG)
    .replace("__THEME_BOOT_SCRIPT__", THEME_BOOT_SCRIPT)
    .replace("__THEME_SHARED_CSS__", THEME_SHARED_CSS + "\n" + TREE_MENU_SHARED_CSS + "\n" + PANEL_DECK_SHARED_CSS)
    .replace("__THEME_SWITCHER_HTML__", THEME_SWITCHER_HTML)
    .replace("__ACCENT_PICKER_HTML__", ACCENT_PICKER_HTML)
    .replace("__THEME_WIDGET_JS__", THEME_WIDGET_JS + "\n" + TREE_MENU_SHARED_JS + "\n" + PANEL_DECK_SHARED_JS)
)

__all__ = ["ADMIN_ZY_HTML"]
