"""Admin console assembly: concatenates the admin fragments into one HTML template.

The returned template still contains the shared theme placeholders
(``__THEME_SHARED_CSS__``, ``__THEME_WIDGET_JS__``, ...); ``gateway.zy.admin_zy_ui``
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
    "styles/base.css",             # shared theme CSS placeholder, sidebar rail, glyphs, collapsible
    "styles/service_status.css",   # FlClash 服务状态 card
    "styles/layout.css",           # main area, grids, KPI / bucket tiles
    "styles/flclash.css",          # FlClash workbench: dashboard, proxies, profiles, connections/logs
    "styles/accounts.css",         # action tiles, account cards, upstream rows, tables
    "styles/lottery.css",          # 四锅调控 pill controls
    "styles/modals.css",           # modals
    "styles/liquid_glass.css",     # Liquid Glass unification + peer cluster card
    "styles/mobile.css",           # mobile portrait shell + ergonomics
    "styles/admin_security.css",   # 管理员后台 2FA / device security
    "styles/liquid_glass_v2.css",  # Liquid Glass v2 surfaces, page action bar, overflow hardening
    "styles/flclash_vps.css",      # VPS监控 dual nodes + history chart
    "styles/members.css",          # 社区成员 row selection + action bar
    "styles/mobile_dock.css",      # appearance popover, grouped dock, FlClash busy state
    "styles/blacklist.css",        # ban reason modal + 封禁名单
    "styles/polish.css",           # later polish passes (accounts, compact mobile, FlClash overflow, failover)
)

VIEWS = (
    "views/shell.html",                     # mobile shell, legacy mobile top, sidebar, <main> opening
    "views/tab_accounts.html",              # #tab-accounts
    "views/tab_keys.html",                  # #tab-keys
    "views/tab_models.html",                # #tab-quotas
    "views/tab_flclash.html",               # #tab-mihomo
    "views/tab_monitor.html",               # #tab-monitor
    "views/tab_logs_audit_blacklist.html",  # #tab-logs, #tab-audit, #tab-blacklist
    "views/tab_settings_security.html",     # #tab-settings, #tab-admin-security, closes </main>
    "views/modals.html",                    # all modals, toast, tooltip
)

SCRIPTS = (
    "scripts/core_transport.js",     # theme widget hook, api/CSRF, stealth 404 guard, session lock, modal / format helpers
    "scripts/core_nav_tree.js",      # poll timers, refresh / save routing, tabs, tree menu, portal bridge, peer cluster
    "scripts/core_2fa.js",           # 2FA / Passkey / step-up, security settings, CSRF init, logout
    "scripts/accounts_pool.js",      # 账号蓄池: pool summary, tier quota / ticket unit editor
    "scripts/accounts.js",           # 账号蓄池: account list, import, probe, cards
    "scripts/keys.js",               # 用户密钥: member list, filters, selection bar, batch operations
    "scripts/keys_roles.js",         # direct grant, ban reason modal, 身份组门禁 config / preview / eviction
    "scripts/models_upstreams.js",   # 模型配额, lottery panel, buckets, upstreams
    "scripts/flclash.js",            # FlClash workbench
    "scripts/vps_monitor.js",        # VPS监控 dual nodes, history chart, monitor dashboard
    "scripts/logs_audit_ops.js",     # masked identity helpers, pager, UA audit, pre-blacklist, logs
    "scripts/logs_settings_ops.js",  # settings, announcements, ops, web login, bootstrap
)


def _join(paths: tuple[str, ...]) -> str:
    return join_assets(*("admin/" + p for p in paths))


@lru_cache(maxsize=1)
def build_admin_html() -> str:
    """Return the full admin console HTML template (theme placeholders not yet substituted)."""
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


__all__ = ["HEAD", "SCRIPTS", "STYLES", "VIEWS", "build_admin_html"]
