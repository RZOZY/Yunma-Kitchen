"""Shared GGGateway-inspired minimalist pale-teal (淡蓝绿) design tokens, 雲猫 Black Cat artwork, & 2-mode theme widget.

Follows Ponytail full-mode discipline:
- Zero external CSS/JS frameworks, external images, or build steps.
- One inline Black Cat identity: the tilted big-eyed black cat cutout `EMPTY_CAT_PNG`
  (204x178 transparent PNG data URI from `brand_assets.py`), reused everywhere:
  1) `BRAND_CAT_HTML` & `FAVICON_LINK_HTML`: brand mark (via `.cat-img` CSS) and browser tab icon.
  2) `GUARD_CAT_SVG`: Same cutout at larger size guarding `/login`.
  3) `SLEEPY_CAT_SVG`: (name kept for compatibility) same cutout rendered as an <img> for empty states.
- Native CSS `color-scheme` + `[data-theme-mode]` strictly supporting 2 modes: `light` (浅色) and `dark` (深色).

Thin facade: the CSS / JS / HTML bodies live in `web/shared/`; this module only assembles and exports them.
"""

from __future__ import annotations

from .brand_assets import EMPTY_CAT_PNG
from .web import read_asset

# Cross-subdomain appearance cookie `zy_appear=<mode>.<accent>`: non-sensitive, whitelist-validated,
# shared by the boot script and the theme widget so both derive the same cookie Domain.
_APPEAR_COOKIE_JS = read_asset("shared", "appear_cookie.js")

THEME_BOOT_SCRIPT = """<script nonce="__CSP_NONCE__">
(function(){__APPEAR_COOKIE_JS__
  var look = readAppearCookie();
  if (!look) {
    look = readStoredAppear();
    if (look) writeAppearCookie(look.mode, look.accent);
  }
  document.documentElement.dataset.themeMode = look ? look.mode : 'light';
  document.documentElement.dataset.fcAccent = look ? look.accent : 'mint';
})();
</script>""".replace("__APPEAR_COOKIE_JS__", _APPEAR_COOKIE_JS)

# Browser tab favicon: the big-eyed black cat cutout itself.
FAVICON_LINK_HTML = f'<link rel="icon" type="image/png" href="{EMPTY_CAT_PNG}" />'

# Primary Brand Mascot Mark: big-eyed black cat cutout (image set once via `.cat-img` CSS).
BRAND_CAT_HTML = """<span class="brand-cat" aria-hidden="true"><span class="cat-img cat-mark-img"></span></span>"""

# Guard Black Cat for /login: same cutout, larger.
GUARD_CAT_SVG = """<span class="cat-img guard-cat-img" aria-hidden="true"></span>"""

# Empty States: same big-eyed black cat cutout as an <img>.
SLEEPY_CAT_SVG = f'<img src="{EMPTY_CAT_PNG}" alt="" class="empty-cat-img" aria-hidden="true" decoding="async" />'

THEME_SHARED_CSS = read_asset("shared", "appear_theme.css").replace("__CAT_IMG_URL__", f'url("{EMPTY_CAT_PNG}")')

THEME_SWITCHER_HTML = """<div class="theme-seg" role="group" aria-label="主题选择">
  <button type="button" data-theme-set="light" title="浅色模式">
    <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>
    <span>浅色</span>
  </button>
  <button type="button" data-theme-set="dark" title="深色模式">
    <svg viewBox="0 0 24 24"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
    <span>深色</span>
  </button>
</div>"""

ACCENT_PICKER_HTML = """<div class="accent-dots" role="group" aria-label="主题种子色">
  <button type="button" class="accent-dot" data-accent-set="mint" style="background:#00897B;" title="薄荷青绿（默认）"></button>
  <button type="button" class="accent-dot" data-accent-set="ocean" style="background:#0277BD;" title="深海蓝"></button>
  <button type="button" class="accent-dot" data-accent-set="indigo" style="background:#5C6BC0;" title="鸢尾紫"></button>
  <button type="button" class="accent-dot" data-accent-set="emerald" style="background:#2E7D32;" title="翡翠绿"></button>
  <button type="button" class="accent-dot" data-accent-set="amber" style="background:#EF6C00;" title="琥珀金"></button>
  <button type="button" class="accent-dot" data-accent-set="sakura" style="background:#D81B60;" title="樱花粉"></button>
</div>"""

THEME_WIDGET_JS = read_asset("shared", "appear_widget.js").replace("__APPEAR_COOKIE_JS__", _APPEAR_COOKIE_JS)

# Single-point tree menu shared by the admin console and the portal.  Kept out of
# THEME_SHARED_CSS / THEME_WIDGET_JS on purpose: /login must not carry any menu code.
# Visible at every viewport.  Hover wake and the pin are desktop-only (above 820px admin / 859px portal).
TREE_MENU_SHARED_CSS = read_asset("shared", "tree_menu.css")

TREE_MENU_SHARED_JS = read_asset("shared", "tree_menu.js")

# Shared equal-height panel deck.  Kept out of THEME_SHARED_CSS / THEME_WIDGET_JS for the same
# reason as the tree menu: /login must not carry any panel code.  Markup contract:
#   .zy-deck-host > .zy-deck[data-surface][data-page-id]
#     > .card.zy-panel[data-panel-id][data-panel-code][data-default-pin] > .zy-panel-head + .zy-panel-body > .zy-panel-flow
# data-panel-id keys the stored preference; data-panel-code ("{surface}.{page_id}.{01..K}") only fixes the position.
PANEL_DECK_SHARED_CSS = read_asset("shared", "panel_deck.css")

PANEL_DECK_SHARED_JS = read_asset("shared", "panel_deck.js")

LOGIN_ZY_HTML = (
    read_asset("shared", "login_zy.html")
    .removesuffix("\n")
    .replace("__FAVICON_LINK_HTML__", FAVICON_LINK_HTML)
    .replace("__THEME_BOOT_SCRIPT__", THEME_BOOT_SCRIPT)
    .replace("__THEME_SHARED_CSS__", THEME_SHARED_CSS)
    .replace("__GUARD_CAT_SVG__", GUARD_CAT_SVG)
    .replace("__THEME_SWITCHER_HTML__", THEME_SWITCHER_HTML)
    .replace("__ACCENT_PICKER_HTML__", ACCENT_PICKER_HTML)
    .replace("__THEME_WIDGET_JS__", THEME_WIDGET_JS)
)
