"""Portal page assembly: concatenates the portal fragments into one HTML template.

The returned template still contains the shared theme placeholders
(``__THEME_SHARED_CSS__``, ``__THEME_WIDGET_JS__``, ...); ``gateway.zy.portal_ui``
substitutes them.  All scripts are concatenated into a single ``<script>`` element, so
top-level functions and variables keep exactly the same global visibility as before
(inline ``onclick="..."`` handlers keep working).

Fragment order matters — CSS later in the list overrides earlier rules, and JS files
reference each other's globals at call time.
"""

from __future__ import annotations

from functools import lru_cache

from .. import join_assets

HEAD = ("views/head.html",)

STYLES = (
    "styles/base.css",           # shared theme CSS placeholder + page-level basics
    "styles/boot_gate.css",      # boot transition view + full-screen gate (401)
    "styles/shell.css",          # authenticated app shell, sidebar, mobile bar/nav, modal
    "styles/records.css",        # 调用记录 (records) page
    "styles/lottery.css",        # 四锅摇号大厅, bowl card, apply box, appeal card
    "styles/liquid_glass.css",   # Liquid Glass unification, mobile dock, appearance controls
    "styles/profile.css",        # 个人中心
    "styles/lottery_arena.css",  # 博弈台 (#p-page-arena)
)

VIEWS = (
    "views/boot_and_gate.html",  # #bootView + #gateView
    "views/shell.html",          # #portalView: mobile top bar, nav, sidebar, <main> opening
    "views/page_lottery.html",   # #p-page-lottery
    "views/page_arena.html",     # #p-page-arena
    "views/page_ticket.html",    # #p-page-ticket
    "views/page_connect.html",   # #p-page-connect
    "views/page_profile.html",   # #p-page-profile (records + reputation sub-views)
    "views/page_guide.html",     # #p-page-guide (接入 / 当量 / 审计 / 续期)
    "views/shell_close.html",    # closes <main> / #portalView
    "views/modals.html",         # #lotApplyModal, toast, tooltip portal
)

SCRIPTS = (
    "scripts/core.js",             # theme widget hook, STATE, helpers, Beijing-time, gate/activation
    "scripts/records.js",          # 调用记录 / 摇号流水
    "scripts/connect_profile.js",  # routing, 个人中心, apply modal, nav badges, key rotation
    "scripts/lottery_draft.js",    # lottery polling, draft state machine, countdown clocks, apply box
    "scripts/lottery.js",          # 四锅摇号大厅 rendering, apply / cancel / release, appeals
    "scripts/boot.js",             # logout, countdown, status rendering, loadPortal() bootstrap
    "scripts/arena.js",            # 博弈台 (#p-page-arena)
)


def _join(paths: tuple[str, ...]) -> str:
    return join_assets(*("portal/" + p for p in paths))


@lru_cache(maxsize=1)
def build_portal_html() -> str:
    """Return the full portal HTML template (theme placeholders not yet substituted)."""
    return (
        _join(HEAD)
        + '<style nonce="__CSP_NONCE__">\n'
        + _join(STYLES)
        + "</style>\n</head>\n<body>\n"
        + _join(VIEWS)
        + '<script nonce="__CSP_NONCE__">\n'
        + _join(SCRIPTS)
        + "</script>\n</body>\n</html>\n"
    )


__all__ = ["HEAD", "SCRIPTS", "STYLES", "VIEWS", "build_portal_html"]
