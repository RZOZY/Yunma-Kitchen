"""Shared GGGateway-inspired minimalist pale-teal (淡蓝绿) design tokens, 雲猫 Black Cat artwork, & 2-mode theme widget.

Follows Ponytail full-mode discipline:
- Zero external CSS/JS frameworks, external images, or build steps.
- One inline Black Cat identity: the tilted big-eyed black cat cutout `EMPTY_CAT_PNG`
  (204x178 transparent PNG data URI from `brand_assets.py`), reused everywhere:
  1) `BRAND_CAT_HTML` & `FAVICON_LINK_HTML`: brand mark (via `.cat-img` CSS) and browser tab icon.
  2) `GUARD_CAT_SVG`: Same cutout at larger size guarding `/login`.
  3) `SLEEPY_CAT_SVG`: (name kept for compatibility) same cutout rendered as an <img> for empty states.
- Native CSS `color-scheme` + `[data-theme-mode]` strictly supporting 2 modes: `light` (浅色) and `dark` (深色).
"""

from __future__ import annotations

from .brand_assets import EMPTY_CAT_PNG

# Cross-subdomain appearance cookie `zy_appear=<mode>.<accent>`: non-sensitive, whitelist-validated,
# shared by the boot script and the theme widget so both derive the same cookie Domain.
_APPEAR_COOKIE_JS = r"""
  var VALID_ACCENTS = ['mint', 'ocean', 'indigo', 'emerald', 'amber', 'sakura'];
  /* Bare public suffixes: second-level registries under a ccTLD, then shared multi-tenant platforms */
  var CC_SUFFIX_RE = /^(?:co|com|net|org|gov|govt|edu|ac|mil|go|or|ne|gr|ad|ed|lg|nic|nom|sch|school|id|biz|info|gob|gouv|gv|re|asso|presse|tm|ltd|plc|me|nhs|police|mod|gen|ind|firm|web|store|arts|rec|pp|msk|spb|asn|csiro|conf|oz|cri|geek|iwi|kiwi|maori|health|parliament|act|nsw|nt|qld|sa|tas|vic|wa|int|pro|ngo|soc|med|law|eng|agr|art|bio|blog|coop|eco|emp|esp|etc|eti|far|fot|fst|g12|ggf|imb|inf|jor|jus|leg|lel|mat|mus|not|ntr|odo|ppg|psc|psi|qsl|radio|slg|srv|taxi|teo|tmp|trd|tur|vet|vlog|wiki|zlg|bj|sh|tj|cq|he|sx|nm|ln|jl|hl|js|zj|ah|fj|jx|sd|ha|hb|hn|gd|gx|hi|sc|gz|yn|xz|sn|gs|qh|nx|xj|tw|hk|mo)\.[a-z]{2}$/;
  var PLATFORM_SUFFIXES = ['github.io', 'gitlab.io', 'pages.dev', 'workers.dev', 'netlify.app', 'vercel.app', 'herokuapp.com', 'appspot.com', 'cloudfront.net', 'azurewebsites.net', 'onrender.com', 'fly.dev', 'railway.app', 'eu.org', 'uk.com', 'us.com', 'de.com', 'eu.com', 'blogspot.com', 'firebaseapp.com', 'web.app', 's3.amazonaws.com'];
  /* '' = host-only cookie: localhost, IPv4, IPv6 and single-label hosts, or a bare public suffix.
     Otherwise the portal host itself, so the admin. / www. siblings share it and nothing wider does. */
  function appearCookieDomain(hostname) {
    var h = String(hostname || '').toLowerCase().replace(/\.+$/, '');
    if (!h || h === 'localhost' || /^\d+(?:\.\d+){3}$/.test(h) || h.indexOf(':') >= 0 || h.indexOf('.') < 0) return '';
    var cand = h.replace(/^(?:admin|www)\./, '');
    if (cand.indexOf('.') < 0 || CC_SUFFIX_RE.test(cand) || PLATFORM_SUFFIXES.indexOf(cand) >= 0) return '';
    return '.' + cand;
  }
  function readAppearCookie() {
    try {
      var parts = document.cookie.split(';');
      for (var i = 0; i < parts.length; i++) {
        var item = parts[i].trim();
        if (item.indexOf('zy_appear=') !== 0) continue;
        var v = item.slice(10).split('.');
        if (v.length === 2 && (v[0] === 'light' || v[0] === 'dark') && VALID_ACCENTS.indexOf(v[1]) >= 0) return { mode: v[0], accent: v[1] };
      }
    } catch (e) {}
    return null;
  }
  function writeAppearCookie(mode, accent) {
    try {
      var base = 'zy_appear=' + mode + '.' + accent + '; Path=/; Max-Age=31536000; SameSite=Lax'
        + (location.protocol === 'https:' ? '; Secure' : '');
      var domain = appearCookieDomain(location.hostname);
      document.cookie = base + (domain ? '; Domain=' + domain : '');
      var cur = domain ? readAppearCookie() : null;
      if (domain && (!cur || cur.mode !== mode || cur.accent !== accent)) document.cookie = base;
    } catch (e) {}
  }
  /* null when this origin has never stored a valid preference */
  function readStoredAppear() {
    try {
      var m = localStorage.getItem('egg_theme'), a = localStorage.getItem('zy_fc_accent');
      var okMode = m === 'light' || m === 'dark', okAccent = VALID_ACCENTS.indexOf(a) >= 0;
      if (okMode || okAccent) return { mode: okMode ? m : 'light', accent: okAccent ? a : 'mint' };
    } catch (e) {}
    return null;
  }
"""

THEME_BOOT_SCRIPT = """<script>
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

THEME_SHARED_CSS = """
  :root,
  html[data-theme-mode="light"] {
    color-scheme: light;
    --bg: #eef7f4;
    --side: #f5fbf9;
    --surface: #ffffff;
    --surface-low: #f3faf8;
    --surface-high: #e3f2ee;
    --border: rgba(14, 48, 44, 0.08);
    --border-strong: rgba(14, 48, 44, 0.14);
    --text: #102422;
    --muted: #56706d;
    --primary: #149688;
    --primary-hover: #0e8275;
    --primary-ink: #0b6d62;
    --primary-soft: rgba(20, 150, 136, 0.13);
    --primary-border: rgba(20, 150, 136, 0.28);
    --brand: var(--primary);
    --brand-ink: var(--primary-ink);
    --brand-soft: var(--primary-soft);
    --brand-border: var(--primary-border);
    --on-primary: #ffffff;
    --cat-body: #141a1c;
    --cat-rim: rgba(255, 255, 255, 0.85);
    --cat-ear-in: #245c56;
    --cat-whisker: #149688;
    --track: rgba(16, 36, 34, 0.08);
    --ok: #158a58;
    --ok-soft: rgba(21, 138, 88, 0.12);
    --warn: #c87108;
    --warn-soft: rgba(200, 113, 8, 0.13);
    --err: #d63638;
    --err-soft: rgba(214, 54, 56, 0.12);
    --info: #0e7c96;
    --info-soft: rgba(14, 124, 150, 0.12);
    --ultra: #0f766e;
    --ultra-soft: rgba(15, 118, 110, 0.14);
    --backdrop: rgba(10, 26, 24, 0.40);
    --shadow-card: 0 0 0 1px rgba(12, 42, 38, 0.02), 0 1px 2px rgba(12, 42, 38, 0.04), 0 6px 18px -4px rgba(12, 42, 38, 0.06), 0 18px 40px -12px rgba(12, 42, 38, 0.05);
    --shadow-pop: 0 10px 28px rgba(12, 42, 38, 0.13);
    /* prism_ui 5-level Surface Container hierarchy (seed-tinted):
       lowest > surface > low > high > highest */
    --surface-lowest: #ffffff;
    --surface-highest: #d6ebe6;
    --outline-variant: rgba(14, 48, 44, 0.06);
    --glass-bg: rgba(255, 255, 255, 0.72);
    --glass-border: rgba(255, 255, 255, 0.55);
    --glass-rim: rgba(255, 255, 255, 0.85);
    --shadow-seg: 0 3px 8px rgba(0, 0, 0, 0.12), 0 1px 1px rgba(0, 0, 0, 0.04);
    --shadow-glass: 0 1px 1px rgba(12, 42, 38, 0.04), 0 12px 32px -6px rgba(12, 42, 38, 0.16);
    --radius-card: 18px;
    --ease-press: cubic-bezier(.2, .8, .2, 1);
    /* Liquid Glass (液态玻璃) optical material — light */
    --liquid-blur: 28px;
    --liquid-bg: rgba(255, 255, 255, 0.58);
    --liquid-bg-soft: rgba(255, 255, 255, 0.52);
    --liquid-bg-strong: rgba(255, 255, 255, 0.66);
    --liquid-input-bg: rgba(255, 255, 255, 0.55);
    --liquid-sheen: linear-gradient(135deg, rgba(255,255,255,0.50) 0%, rgba(255,255,255,0.16) 22%, rgba(255,255,255,0.05) 44%, rgba(255,255,255,0.02) 60%, rgba(255,255,255,0.12) 82%, rgba(255,255,255,0.26) 100%);
    --liquid-edge-top: rgba(255, 255, 255, 0.72);
    --liquid-edge-bottom: rgba(12, 42, 38, 0.08);
    --liquid-caustic: radial-gradient(120% 60% at 50% 115%, color-mix(in srgb, var(--primary) 18%, transparent) 0%, transparent 62%);
    --liquid-btn-gloss: linear-gradient(180deg, rgba(255,255,255,0.26) 0%, rgba(255,255,255,0.06) 48%, rgba(255,255,255,0) 52%);
    /* Static multi-colour fluid aura: jade (accent) / sky / cool white / warm light */
    --liquid-aura-1: color-mix(in srgb, var(--primary) 30%, transparent);
    --liquid-aura-2: color-mix(in srgb, color-mix(in srgb, var(--primary) 40%, #7cc6f2) 28%, transparent);
    --liquid-aura-3: rgba(255, 255, 255, 0.78);
    --liquid-aura-4: color-mix(in srgb, color-mix(in srgb, var(--primary) 30%, #ffd8a6) 24%, transparent);
    --liquid-aura-base: linear-gradient(165deg, color-mix(in srgb, var(--primary) 7%, transparent) 0%, rgba(255,255,255,0) 46%, color-mix(in srgb, #8fd0f5 8%, transparent) 100%);
  }

  html[data-theme-mode="dark"] {
    color-scheme: dark;
    --bg: #0c1413;
    --side: #101a18;
    --surface: #131e1c;
    --surface-low: #101917;
    --surface-high: #1a2926;
    --border: rgba(214, 244, 238, 0.08);
    --border-strong: rgba(214, 244, 238, 0.15);
    --text: #e9f5f2;
    --muted: #8aa5a1;
    --primary: #63d8c8;
    --primary-hover: #7de5d6;
    --primary-ink: #5eead4;
    --primary-soft: rgba(94, 234, 212, 0.15);
    --primary-border: rgba(94, 234, 212, 0.30);
    --on-primary: #052622;
    --cat-body: #0c1012;
    --cat-rim: rgba(196, 245, 236, 0.78);
    --cat-ear-in: #2d6f67;
    --cat-whisker: #8ceadf;
    --track: rgba(255, 255, 255, 0.09);
    --ok: #47c27e;
    --ok-soft: rgba(71, 194, 126, 0.15);
    --warn: #f4a538;
    --warn-soft: rgba(244, 165, 56, 0.15);
    --err: #f06a72;
    --err-soft: rgba(240, 106, 114, 0.15);
    --info: #5cc8e0;
    --info-soft: rgba(92, 200, 224, 0.15);
    --ultra: #5eead4;
    --ultra-soft: rgba(94, 234, 212, 0.16);
    --backdrop: rgba(3, 10, 9, 0.68);
    --shadow-card: 0 0 0 1px rgba(214, 244, 238, 0.02), 0 1px 2px rgba(0, 0, 0, 0.30), 0 10px 28px -8px rgba(0, 0, 0, 0.40);
    --shadow-pop: 0 14px 36px rgba(0, 0, 0, 0.54);
    --surface-lowest: #08100f;
    --surface-highest: #223430;
    --outline-variant: rgba(214, 244, 238, 0.05);
    --glass-bg: rgba(22, 34, 32, 0.68);
    --glass-border: rgba(214, 244, 238, 0.10);
    --glass-rim: rgba(255, 255, 255, 0.08);
    --shadow-seg: 0 2px 6px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.07);
    --shadow-glass: 0 1px 1px rgba(0, 0, 0, 0.30), 0 16px 40px -8px rgba(0, 0, 0, 0.60);
    /* Liquid Glass (液态玻璃) optical material — dark, jade-tinted specular rim */
    --liquid-bg: rgba(18, 30, 28, 0.58);
    --liquid-bg-soft: rgba(18, 30, 28, 0.52);
    --liquid-bg-strong: rgba(18, 30, 28, 0.66);
    --liquid-input-bg: rgba(8, 16, 15, 0.45);
    --liquid-sheen: linear-gradient(135deg, rgba(180,255,236,0.15) 0%, rgba(180,255,236,0.06) 22%, rgba(180,255,236,0.02) 44%, rgba(255,255,255,0) 62%, rgba(140,234,223,0.05) 82%, rgba(140,234,223,0.10) 100%);
    --liquid-edge-top: rgba(190, 255, 240, 0.12);
    --liquid-edge-bottom: rgba(0, 0, 0, 0.38);
    --liquid-caustic: radial-gradient(120% 60% at 50% 115%, color-mix(in srgb, var(--primary) 16%, transparent) 0%, transparent 62%);
    --liquid-btn-gloss: linear-gradient(180deg, rgba(255,255,255,0.16) 0%, rgba(255,255,255,0.03) 48%, rgba(255,255,255,0) 52%);
    /* Deep emerald / obsidian glow layers */
    --liquid-aura-1: color-mix(in srgb, var(--primary) 22%, transparent);
    --liquid-aura-2: color-mix(in srgb, color-mix(in srgb, var(--primary) 45%, #1d6b8f) 18%, transparent);
    --liquid-aura-3: rgba(120, 230, 210, 0.06);
    --liquid-aura-4: color-mix(in srgb, color-mix(in srgb, var(--primary) 40%, #0b3d33) 30%, transparent);
    --liquid-aura-base: linear-gradient(165deg, color-mix(in srgb, var(--primary) 6%, transparent) 0%, rgba(0,0,0,0) 50%, rgba(4,10,9,0.35) 100%);
  }

  /* FlClash Material 3 Dynamic Seed Accents (Light & Dark) */
  html[data-fc-accent="ocean"] {
    --primary: #0277bd; --primary-hover: #015f97; --primary-ink: #01579b;
    --primary-soft: rgba(2, 119, 189, 0.13); --primary-border: rgba(2, 119, 189, 0.28);
    --bg: #eef5fa; --side: #f5f9fc; --surface-low: #f3f8fc; --surface-high: #e1eef7;
    --surface-highest: #d3e5f2;
  }
  html[data-theme-mode="dark"][data-fc-accent="ocean"] {
    --primary: #4fc3f7; --primary-hover: #81d4fa; --primary-ink: #81d4fa;
    --primary-soft: rgba(79, 195, 247, 0.15); --primary-border: rgba(79, 195, 247, 0.30);
    --on-primary: #042030; --bg: #0b1217; --side: #0f171d; --surface: #131d25; --surface-low: #101820; --surface-high: #1a2733;
    --surface-highest: #22323f; --surface-lowest: var(--bg);
  }
  html[data-fc-accent="indigo"] {
    --primary: #5c6bc0; --primary-hover: #4957a8; --primary-ink: #3949ab;
    --primary-soft: rgba(92, 107, 192, 0.13); --primary-border: rgba(92, 107, 192, 0.28);
    --bg: #f1f2fa; --side: #f7f8fc; --surface-low: #f4f5fb; --surface-high: #e6e8f6;
    --surface-highest: #dadef1;
  }
  html[data-theme-mode="dark"][data-fc-accent="indigo"] {
    --primary: #9fa8da; --primary-hover: #c5cae9; --primary-ink: #b3bcf5;
    --primary-soft: rgba(159, 168, 218, 0.16); --primary-border: rgba(159, 168, 218, 0.30);
    --on-primary: #141833; --bg: #0e1019; --side: #121520; --surface: #171a28; --surface-low: #131622; --surface-high: #202438;
    --surface-highest: #2a2f47; --surface-lowest: var(--bg);
  }
  html[data-fc-accent="emerald"] {
    --primary: #2e7d32; --primary-hover: #236327; --primary-ink: #1b5e20;
    --primary-soft: rgba(46, 125, 50, 0.13); --primary-border: rgba(46, 125, 50, 0.28);
    --bg: #eef7f0; --side: #f5fbf6; --surface-low: #f3faf4; --surface-high: #e2f1e5;
    --surface-highest: #d4ebd9;
  }
  html[data-theme-mode="dark"][data-fc-accent="emerald"] {
    --primary: #66bb6a; --primary-hover: #81c784; --primary-ink: #81c784;
    --primary-soft: rgba(102, 187, 106, 0.15); --primary-border: rgba(102, 187, 106, 0.30);
    --on-primary: #072409; --bg: #0c140e; --side: #101a12; --surface: #142017; --surface-low: #111b13; --surface-high: #1c2c20;
    --surface-highest: #243829; --surface-lowest: var(--bg);
  }
  html[data-fc-accent="amber"] {
    --primary: #ef6c00; --primary-hover: #d35e00; --primary-ink: #bf5400;
    --primary-soft: rgba(239, 108, 0, 0.13); --primary-border: rgba(239, 108, 0, 0.28);
    --bg: #faf4ec; --side: #fdf9f4; --surface-low: #fcf7f0; --surface-high: #f5eadc;
    --surface-highest: #efdfca;
  }
  html[data-theme-mode="dark"][data-fc-accent="amber"] {
    --primary: #ffb74d; --primary-hover: #ffcc80; --primary-ink: #ffcc80;
    --primary-soft: rgba(255, 183, 77, 0.16); --primary-border: rgba(255, 183, 77, 0.30);
    --on-primary: #2b1500; --bg: #15110b; --side: #1b160f; --surface: #221c13; --surface-low: #1d1810; --surface-high: #2d2418;
    --surface-highest: #3a2f1f; --surface-lowest: var(--bg);
  }
  html[data-fc-accent="sakura"] {
    --primary: #d81b60; --primary-hover: #b81551; --primary-ink: #ad1457;
    --primary-soft: rgba(216, 27, 96, 0.12); --primary-border: rgba(216, 27, 96, 0.28);
    --bg: #faf1f5; --side: #fdf7fa; --surface-low: #fcf4f8; --surface-high: #f5e3ec;
    --surface-highest: #efd5e2;
  }
  html[data-theme-mode="dark"][data-fc-accent="sakura"] {
    --primary: #f48fb1; --primary-hover: #f8bbd0; --primary-ink: #f8bbd0;
    --primary-soft: rgba(244, 143, 177, 0.16); --primary-border: rgba(244, 143, 177, 0.30);
    --on-primary: #2d0716; --bg: #160e12; --side: #1c1217; --surface: #23161d; --surface-low: #1e1319; --surface-high: #2f1e27;
    --surface-highest: #3c2732; --surface-lowest: var(--bg);
  }

  /* FlClash Seed Accent Dots */
  .accent-dots {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    padding: 4px 8px; border-radius: 999px;
    background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface-low));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom);
  }
  .accent-dot {
    appearance: none; width: 14px; height: 14px; border-radius: 50%; padding: 0;
    border: 2px solid transparent; cursor: pointer; flex-shrink: 0;
    transition: transform .15s ease, box-shadow .15s ease;
  }
  .accent-dot:hover { transform: scale(1.18); }
  .accent-dot[aria-pressed="true"] {
    box-shadow: 0 0 0 2px var(--surface), 0 0 0 3.6px var(--text);
    transform: scale(1.08);
  }

  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Inter", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }
  .tnum { font-variant-numeric: tabular-nums; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  .muted { color: var(--muted); font-size: 0.84rem; }
  .hidden { display: none !important; }

  ::-webkit-scrollbar { width: 6px; height: 6px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border-strong); border-radius: 999px; }

  /* 2-mode Theme Switcher (浅色 / 深色, FlClash M3 Pill) */
  .theme-seg {
    display: inline-flex; align-items: center; padding: 3px; gap: 2px;
    border-radius: 999px; background: var(--liquid-sheen), color-mix(in srgb, var(--surface-high) 62%, transparent);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
  }
  .theme-seg button {
    appearance: none; border: 1px solid transparent; background: transparent; color: var(--muted);
    font-size: 12px; font-weight: 500; line-height: 1; padding: 6px 11px; border-radius: 999px;
    cursor: pointer; display: inline-flex; align-items: center; gap: 5px; white-space: nowrap;
    transition: background .2s var(--ease-press), color .2s ease, box-shadow .2s ease, transform .12s var(--ease-press);
  }
  .theme-seg button:hover { color: var(--text); }
  .theme-seg button:active { transform: scale(0.97); }
  .theme-seg button[aria-pressed="true"] {
    background: var(--surface); color: var(--primary-ink); font-weight: 600;
    box-shadow: var(--shadow-seg);
  }
  html[data-theme-mode="dark"] .theme-seg button[aria-pressed="true"] { background: var(--surface-highest); }
  .theme-seg svg { width: 13px; height: 13px; stroke: currentColor; fill: none; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; }

  /* 雲猫 Black Cat Mascot Brand Mark */
  .brand-cat {
    width: 38px; height: 38px; border-radius: 12px;
    background: linear-gradient(145deg, var(--primary-soft), var(--surface-high));
    border: 1px solid var(--primary-border);
    display: inline-flex; align-items: center; justify-content: center;
    flex-shrink: 0; overflow: hidden; position: relative;
    transition: transform .18s cubic-bezier(.34,1.56,.64,1);
  }
  .brand-cat:hover { transform: translateY(-1px) scale(1.04); }
  .cat-img { display: block; background: __CAT_IMG_URL__ center center / contain no-repeat; }
  .cat-mark-img { width: 88%; height: 88%; }
  .guard-cat-img { width: 62px; height: 62px; }
  .boot-cat-img, .gate-cat-img { align-self: center; }
  .cat-ear-fill {
    fill: #060708;
    stroke: #f7fbfa;
    stroke-width: 1.5;
    stroke-linejoin: round;
  }
  .cat-sketch {
    fill: none; stroke: rgba(255, 255, 255, 0.72);
    stroke-width: 0.9; stroke-linecap: round; stroke-linejoin: round;
  }
  .cat-whiskers {
    fill: none; stroke: rgba(255, 255, 255, 0.88);
    stroke-width: 1.25; stroke-linecap: round;
  }
  .cat-eyes {
    transform-origin: 32px 38px;
    animation: catBlink 7.5s infinite;
  }
  @keyframes catBlink {
    0%, 94%, 98%, 100% { transform: scaleY(1); }
    96% { transform: scaleY(0.12); }
  }
  @media (prefers-reduced-motion: reduce) {
    .cat-eyes { animation: none; }
  }
  .guard-cat-svg { width: 72px; height: 72px; display: block; }
  .guard-cat-svg .cat-eyes { transform-origin: 36px 43px; }
  .sleepy-cat-svg { width: 112px; height: 64px; display: block; }

  /* GGGateway SectionTitle, GatewayCard & Divider */
  .sec-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    margin: 20px 0 8px; padding: 0 3px;
  }
  .sec-title {
    font-size: 0.82rem; font-weight: 600; color: var(--muted);
    letter-spacing: 0.02em; display: inline-flex; align-items: center; gap: 6px;
  }
  .sec-link {
    appearance: none; border: 0; background: transparent; padding: 2px 4px;
    font-size: 0.8rem; font-weight: 600; color: var(--primary-ink);
    cursor: pointer; display: inline-flex; align-items: center; gap: 2px; text-decoration: none;
  }
  .sec-link:hover { opacity: 0.82; }
  .card {
    background: var(--liquid-sheen), var(--liquid-bg, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border); border-radius: var(--radius-card, 18px);
    padding: 16px 18px; margin-bottom: 14px; box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
  }

  /* prism_ui InsetGroupedList */
  .inset-group {
    background: var(--liquid-sheen), var(--liquid-bg, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border); border-radius: 16px;
    overflow: hidden; box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass); margin-bottom: 14px;
  }
  .inset-row {
    position: relative; display: flex; align-items: center; gap: 12px;
    min-height: 46px; padding: 11px 16px; color: var(--text); text-decoration: none;
    transition: background .14s ease;
  }
  .inset-row + .inset-row::before {
    content: ""; position: absolute; top: 0; left: 16px; right: 0;
    height: 1px; background: var(--border);
  }
  a.inset-row:hover, .inset-row.clickable:hover { background: color-mix(in srgb, var(--surface-low) 70%, transparent); cursor: pointer; }
  a.inset-row:active, .inset-row.clickable:active { background: var(--surface-high); }
  .inset-row .grow { flex: 1; min-width: 0; }
  .inset-row .trail { color: var(--muted); font-size: 0.82rem; display: inline-flex; align-items: center; gap: 6px; }

  /* iOS-27 / prism_ui Liquid Glass (液态玻璃) material */
  .glass-surface, .liquid-card, .liquid-pill, .liquid-dock {
    background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), inset 1px 0 0 var(--liquid-edge-top), var(--shadow-glass);
  }
  :where(.glass-surface, .liquid-card, .liquid-pill, .liquid-dock) { position: relative; isolation: isolate; }
  .glass-surface::after, .liquid-card::after, .liquid-dock::after {
    content: ""; position: absolute; inset: 0; border-radius: inherit;
    background: var(--liquid-caustic); pointer-events: none; z-index: -1;
  }
  .liquid-card { border-radius: var(--radius-card, 18px); }
  .liquid-pill { border-radius: 999px; }
  .liquid-dock { border-radius: 22px; }
  .liquid-pill, .liquid-dock button, button.liquid-card, a.liquid-card {
    transition: background-color .2s ease, box-shadow .2s ease, transform .14s var(--ease-press), filter .2s ease;
  }
  .liquid-pill:hover, button.liquid-card:hover, a.liquid-card:hover {
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--liquid-bg));
  }
  .liquid-pill:active, button.liquid-card:active, a.liquid-card:active { transform: scale(0.98); filter: brightness(1.03); }

  /* Static ambient Liquid Aura mesh (GPU-friendly, no animation) */
  body::before, .liquid-aura-bg {
    content: ""; position: fixed; inset: 0; pointer-events: none;
    background:
      radial-gradient(46% 40% at 8% 4%, var(--liquid-aura-1), transparent 68%),
      radial-gradient(40% 36% at 96% 12%, var(--liquid-aura-2), transparent 70%),
      radial-gradient(34% 30% at 56% 42%, var(--liquid-aura-3), transparent 72%),
      radial-gradient(44% 40% at 86% 94%, var(--liquid-aura-1), transparent 70%),
      radial-gradient(40% 36% at 12% 90%, var(--liquid-aura-4), transparent 70%),
      radial-gradient(26% 22% at 34% 70%, var(--liquid-aura-2), transparent 72%),
      var(--liquid-aura-base);
  }
  body::before { z-index: -1; }
  .liquid-aura-bg { z-index: 0; }

  /* Segmented controls inherit Liquid Glass polish */
  .seg-ctrl {
    display: inline-flex; align-items: center; padding: 3px; gap: 2px;
    border-radius: 999px; background: var(--liquid-sheen), color-mix(in srgb, var(--surface-high) 62%, transparent);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
  }
  .seg-ctrl button {
    appearance: none; border: 0; background: transparent; color: var(--muted);
    font-size: 12px; font-weight: 600; line-height: 1; padding: 7px 12px; border-radius: 999px; cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center; gap: 5px; white-space: nowrap;
    transition: background .2s var(--ease-press), color .2s ease, box-shadow .2s ease, transform .12s var(--ease-press);
  }
  .seg-ctrl button:hover { color: var(--text); }
  .seg-ctrl button:active { transform: scale(0.97); }
  .seg-ctrl button.active, .seg-ctrl button[aria-pressed="true"] { background: var(--surface); color: var(--primary-ink); box-shadow: var(--shadow-seg); }
  html[data-theme-mode="dark"] .seg-ctrl button.active,
  html[data-theme-mode="dark"] .seg-ctrl button[aria-pressed="true"] { background: var(--surface-highest); }
  .theme-seg, .seg-ctrl { box-shadow: inset 0 1px 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom); }
  .theme-seg button[aria-pressed="true"], .seg-ctrl button.active, .seg-ctrl button[aria-pressed="true"] {
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface));
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-seg);
  }
  html[data-theme-mode="dark"] .theme-seg button[aria-pressed="true"],
  html[data-theme-mode="dark"] .seg-ctrl button.active,
  html[data-theme-mode="dark"] .seg-ctrl button[aria-pressed="true"] {
    background: var(--liquid-sheen), color-mix(in srgb, var(--surface-highest) 78%, transparent);
  }
  .theme-seg button:not([aria-pressed="true"]):hover, .seg-ctrl button:not(.active):not([aria-pressed="true"]):hover {
    background: color-mix(in srgb, var(--liquid-bg-soft) 60%, transparent);
  }
  .g-div { height: 1px; background: var(--border); margin: 12px 0; border: 0; }

  /* GGGateway Split OverviewMetrics Row (Dashboard.kt) */
  .metric-split { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .metric-col { flex: 1; min-width: 110px; padding: 2px 4px; }
  .metric-col.clickable { cursor: pointer; border-radius: 9px; transition: background .14s ease; }
  .metric-col.clickable:hover { background: var(--surface-low); }
  .metric-lbl { font-size: 0.76rem; color: var(--muted); font-weight: 500; margin-bottom: 3px; }
  .metric-val { font-size: 1.15rem; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.2; }
  .v-div { width: 1px; height: 34px; background: var(--border); flex-shrink: 0; }

  /* GGGateway Multi-Segment PoolHealth Bar (Accounts.kt) */
  .pool-bar {
    height: 6px; width: 100%; border-radius: 999px; background: var(--track);
    overflow: hidden; display: flex; gap: 2px;
  }
  .pool-seg { height: 100%; border-radius: 999px; transition: width .25s ease; }

  /* GGGateway Centered EmptyState with Sleepy Black Cat */
  .empty-state {
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; padding: 24px 16px; gap: 8px;
  }
  .empty-cat-pad {
    padding: 0; border-radius: 0; background: transparent; border: 0; box-shadow: none;
    display: flex; align-items: center; justify-content: center; margin: 0 auto 4px;
  }
  .empty-cat-img {
    width: 112px;
    height: auto;
    display: block;
    margin: 0 auto;
    object-fit: contain;
    filter: drop-shadow(0 8px 18px rgba(0, 0, 0, 0.14));
    user-select: none;
    -webkit-user-drag: none;
  }
  .empty-title { font-size: 0.98rem; font-weight: 600; color: var(--text); }
  .empty-sub { font-size: 0.83rem; color: var(--muted); max-width: 380px; line-height: 1.55; }

  /* GGGateway Material3 Pill Switch */
  .g-switch {
    appearance: none; width: 38px; height: 22px; border-radius: 999px;
    background: var(--surface-high); border: 1px solid var(--border-strong);
    position: relative; cursor: pointer; flex-shrink: 0; padding: 0;
    transition: background .16s ease, border-color .16s ease;
  }
  .g-switch::after {
    content: ""; position: absolute; top: 2px; left: 2px;
    width: 16px; height: 16px; border-radius: 50%;
    background: var(--muted); transition: transform .16s ease, background .16s ease;
  }
  .g-switch[aria-checked="true"] { background: var(--primary); border-color: var(--primary); }
  .g-switch[aria-checked="true"]::after { transform: translateX(16px); background: var(--on-primary); }

  /* GGGateway 6px Tonal Badges & DotStatusText */
  .badge {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 2.5px 7px; border-radius: 6px;
    font-size: 0.74rem; font-weight: 600; line-height: 1.35;
    white-space: nowrap; font-variant-numeric: tabular-nums;
  }
  .b-ok { background: var(--ok-soft); color: var(--ok); }
  .b-warn { background: var(--warn-soft); color: var(--warn); }
  .b-err { background: var(--err-soft); color: var(--err); }
  .b-info { background: var(--info-soft); color: var(--info); }
  .b-ultra { background: var(--ultra-soft); color: var(--ultra); }
  .b-primary { background: var(--primary-soft); color: var(--primary-ink); }
  .b-dim { background: var(--surface-high); color: var(--muted); }

  .dot-st {
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 0.78rem; font-weight: 500;
  }
  .dot-st::before {
    content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex-shrink: 0;
  }
  .dot-ok { color: var(--ok); }
  .dot-warn { color: var(--warn); }
  .dot-err { color: var(--err); }

  /* Buttons (FlClash Material 3 Rounded Pills) */
  .btn {
    appearance: none; border: 1px solid transparent; border-radius: 999px;
    padding: 8px 16px; font-size: 0.85rem; font-weight: 600; line-height: 1.25;
    cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    text-decoration: none; background: var(--primary); color: var(--on-primary);
    transition: background .14s ease, border-color .14s ease, color .14s ease, opacity .14s ease, transform .12s var(--ease-press), box-shadow .2s ease, filter .2s ease;
    white-space: nowrap; -webkit-tap-highlight-color: transparent;
  }
  .btn:hover { background: var(--primary-hover); }
  .btn:active:not(:disabled) { transform: scale(0.97); filter: brightness(1.04); }
  .btn, .btn-primary, .btn-amber {
    background-image: var(--liquid-btn-gloss);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28), 0 6px 16px -10px var(--primary);
  }
  .btn:not(.btn-ghost):not(.btn-tonal):not(.btn-red):not(.btn-danger):not(.btn-green):hover:not(:disabled) { box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.34), 0 8px 20px -10px var(--primary); }
  .btn:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--primary-soft); }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn svg { width: 15px; height: 15px; stroke: currentColor; fill: none; stroke-width: 1.85; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; }
  .btn-primary, .btn-amber { background: var(--primary); color: var(--on-primary); }
  .btn-primary:hover, .btn-amber:hover { background: var(--primary-hover); }
  .btn-tonal { background: var(--liquid-sheen), var(--primary-soft); color: var(--primary-ink); border-color: var(--primary-border); box-shadow: inset 0 1px 0 var(--liquid-edge-top); }
  .btn-tonal:hover { background: var(--liquid-sheen), var(--primary-border); box-shadow: inset 0 1px 0 var(--liquid-edge-top); }
  .btn-ghost {
    background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface-low)); color: var(--text); border-color: var(--glass-border);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom);
  }
  .btn-ghost:hover { background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface-high)); box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom); }
  .btn-red, .btn-danger { background: var(--err-soft); color: var(--err); border-color: transparent; box-shadow: inset 0 1px 0 var(--liquid-edge-top); }
  .btn-red:hover, .btn-danger:hover { border-color: var(--err); }
  .btn-green { background: var(--ok-soft); color: var(--ok); border-color: transparent; box-shadow: inset 0 1px 0 var(--liquid-edge-top); }
  .btn-green:hover { border-color: var(--ok); }
  .btn-sm { padding: 5px 12px; font-size: 0.78rem; border-radius: 999px; }

  /* Clean Inputs */
  input, select, textarea {
    background: var(--liquid-input-bg, var(--surface-low)); border: 1px solid var(--border-strong); color: var(--text);
    border-radius: 12px; padding: 8px 12px; font-size: 0.86rem; width: 100%; outline: none;
    transition: border-color .15s ease, box-shadow .15s ease, background .15s ease;
  }
  input:focus, select:focus, textarea:focus {
    border-color: var(--primary); background: var(--liquid-bg-strong, var(--surface)); box-shadow: 0 0 0 3px var(--primary-soft);
  }

  /* Viewport-clamped ? Tooltip Portal */
  .tip {
    position: relative; display: inline-flex; align-items: center; justify-content: center;
    width: 16px; height: 16px; border-radius: 50%; font-size: 10.5px; font-weight: 700;
    color: var(--muted); border: 1px solid var(--border-strong); background: var(--surface-low);
    cursor: help; flex-shrink: 0; user-select: none; transition: color .14s, border-color .14s, background .14s;
  }
  .tip:hover, .tip:focus { color: var(--primary-ink); border-color: var(--primary); background: var(--primary-soft); outline: none; }
  #zyTipBox {
    position: fixed; left: -9999px; top: -9999px; width: max-content; max-width: 310px;
    padding: 9px 12px; border-radius: 10px; font-size: 12.5px; font-weight: 400; line-height: 1.55;
    color: var(--text); background: var(--glass-bg); border: 1px solid var(--glass-border);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass); pointer-events: none;
    opacity: 0; visibility: hidden; transition: opacity .12s ease; z-index: 9999; white-space: normal;
  }
  #zyTipBox.show { opacity: 1; visibility: visible; }

  /* Toast */
  .toast {
    position: fixed; right: 20px; bottom: 20px;
    background: var(--glass-bg); color: var(--text); border: 1px solid var(--glass-border);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    padding: 10px 16px; border-radius: 14px; font-size: 0.86rem; font-weight: 500;
    box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass); opacity: 0; transform: translateY(6px) scale(0.98); pointer-events: none;
    transition: opacity .2s ease, transform .2s var(--ease-press); z-index: 500;
  }
  .toast.show { opacity: 1; transform: translateY(0) scale(1); }

  /* Floating notifications & modal surfaces: Liquid Glass */
  html .toast, html #zyTipBox, html .modal, html .p-modal {
    background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border-color: var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), inset 1px 0 0 var(--liquid-edge-top), var(--shadow-glass);
  }
""".replace("__CAT_IMG_URL__", f'url("{EMPTY_CAT_PNG}")')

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

THEME_WIDGET_JS = """
(function initEggThemeAndTips() {__APPEAR_COOKIE_JS__  function syncThemeButtons(mode) {
    document.querySelectorAll('[data-theme-set]').forEach(function(btn) {
      btn.setAttribute('aria-pressed', btn.getAttribute('data-theme-set') === mode ? 'true' : 'false');
    });
  }
  function syncAccentButtons(accent) {
    document.querySelectorAll('[data-accent-set]').forEach(function(btn) {
      btn.setAttribute('aria-pressed', btn.getAttribute('data-accent-set') === accent ? 'true' : 'false');
    });
  }
  function currentMode() { return document.documentElement.dataset.themeMode === 'dark' ? 'dark' : 'light'; }
  function currentAccent() {
    var a = document.documentElement.dataset.fcAccent;
    return VALID_ACCENTS.indexOf(a) >= 0 ? a : 'mint';
  }
  function storeLocal(key, value) {
    try { if (localStorage.getItem(key) !== value) localStorage.setItem(key, value); } catch (e) {}
  }
  /* The cookie is written before localStorage: other tabs re-read it on the storage event */
  window.setEggTheme = function(mode) {
    var clean = (mode === 'dark') ? 'dark' : 'light';
    document.documentElement.dataset.themeMode = clean;
    writeAppearCookie(clean, currentAccent());
    storeLocal('egg_theme', clean);
    syncThemeButtons(clean);
  };
  window.setEggAccent = function(accent) {
    var clean = (VALID_ACCENTS.indexOf(accent) >= 0) ? accent : 'mint';
    document.documentElement.dataset.fcAccent = clean;
    writeAppearCookie(currentMode(), clean);
    storeLocal('zy_fc_accent', clean);
    syncAccentButtons(clean);
  };
  /* Align this tab with a choice made in another tab or on a sibling subdomain */
  function syncAppear() {
    var look = readAppearCookie() || readStoredAppear();
    if (look) {
      var root = document.documentElement;
      if (root.dataset.themeMode !== look.mode) root.dataset.themeMode = look.mode;
      if (root.dataset.fcAccent !== look.accent) root.dataset.fcAccent = look.accent;
      storeLocal('egg_theme', look.mode);
      storeLocal('zy_fc_accent', look.accent);
    }
    syncThemeButtons(currentMode());
    syncAccentButtons(currentAccent());
  }
  syncAppear();
  window.addEventListener('focus', syncAppear);
  window.addEventListener('pageshow', syncAppear);
  window.addEventListener('storage', function(e) {
    if (!e.key || e.key === 'egg_theme' || e.key === 'zy_fc_accent') syncAppear();
  });
  document.addEventListener('visibilitychange', function() {
    if (document.visibilityState === 'visible') syncAppear();
  });
  document.addEventListener('click', function(e) {
    var btn = e.target && e.target.closest ? e.target.closest('[data-theme-set]') : null;
    if (btn) { window.setEggTheme(btn.getAttribute('data-theme-set')); return; }
    var ab = e.target && e.target.closest ? e.target.closest('[data-accent-set]') : null;
    if (ab) window.setEggAccent(ab.getAttribute('data-accent-set'));
  });

  var box = document.getElementById('zyTipBox');
  if (!box) return;
  var activeTip = null;
  function showTip(el) {
    var text = el.getAttribute('data-tip');
    if (!text) return;
    activeTip = el;
    box.textContent = text;
    box.style.left = '0px';
    box.style.top = '0px';
    box.classList.add('show');
    var r = el.getBoundingClientRect();
    var bw = box.offsetWidth, bh = box.offsetHeight, pad = 10;
    var top = (r.top < bh + 20) ? (r.bottom + 8) : (r.top - bh - 8);
    if (top + bh > window.innerHeight - pad) top = Math.max(pad, r.top - bh - 8);
    if (top < pad) top = pad;
    var left = r.left + (r.width / 2) - (bw / 2);
    if (left < pad) left = pad;
    if (left + bw > window.innerWidth - pad) left = Math.max(pad, window.innerWidth - bw - pad);
    box.style.left = Math.round(left) + 'px';
    box.style.top = Math.round(top) + 'px';
  }
  function hideTip() {
    activeTip = null;
    box.classList.remove('show');
    box.style.left = '-9999px';
    box.style.top = '-9999px';
  }
  document.addEventListener('mouseover', function(e) {
    var t = e.target && e.target.closest ? e.target.closest('.tip[data-tip]') : null;
    if (t) showTip(t);
  });
  document.addEventListener('mouseout', function(e) {
    if (activeTip && (!e.relatedTarget || !activeTip.contains(e.relatedTarget))) hideTip();
  });
  document.addEventListener('focusin', function(e) {
    var t = e.target && e.target.closest ? e.target.closest('.tip[data-tip]') : null;
    if (t) showTip(t);
  });
  document.addEventListener('focusout', function() { if (activeTip) hideTip(); });
  window.addEventListener('scroll', hideTip, true);
})();
""".replace("__APPEAR_COOKIE_JS__", _APPEAR_COOKIE_JS)

# Single-point tree menu shared by the admin console and the portal.  Kept out of
# THEME_SHARED_CSS / THEME_WIDGET_JS on purpose: /login must not carry any menu code.
# Visible at every viewport.  Hover wake and the pin are desktop-only (above 820px admin / 859px portal).
TREE_MENU_SHARED_CSS = """
  /* ==================== Shared bottom-left tree menu (Liquid Glass) ==================== */
  /* 栈绝对定位，容器宽度恒等于底座，半隐位移因此始终是底座的一半 */
  .zy-tree-menu {
    --tree-cell: 54px; --tree-gap: 8px;
    display: block; position: fixed; z-index: 70; width: var(--tree-cell); height: var(--tree-cell);
    left: max(10px, env(safe-area-inset-left)); bottom: calc(12px + env(safe-area-inset-bottom));
    transition: left .32s var(--ease-press, ease), transform .32s var(--ease-press, ease), opacity .32s ease;
  }
  /* 全视口显示：优先级高于页面样式里遗留的单类隐藏规则 */
  nav.zy-tree-menu { display: block; }
  .zy-tree-menu.is-peeking { left: 0; transform: translateX(-50%); opacity: 0.45; }
  /* 有告警圆点时半隐态保持不透明，只淡化猫猫本体 */
  .zy-tree-menu.is-peeking:has(.peer-dot:is(.warn, .err, .info):not(.hidden)) { opacity: 1; }
  .zy-tree-menu.is-peeking:has(.peer-dot:is(.warn, .err, .info):not(.hidden)):not(:has(:focus-visible)) .zy-tree-base-glyph { opacity: 0.5; }
  .zy-tree-menu.is-peeking:has(:focus-visible) { left: max(10px, env(safe-area-inset-left)); transform: none; opacity: 1; }
  /* 半隐时向右扩大触控热区 */
  .zy-tree-menu.is-peeking .zy-tree-base::before { content: ""; position: absolute; inset: -8px -18px -8px 0; }
  .zy-tree-stack {
    position: absolute; left: 0; bottom: calc(100% + var(--tree-gap)); width: 100%;
    display: flex; flex-direction: column; gap: var(--tree-gap);
  }
  /* 透明桥接：鼠标跨越栈底与底座之间的缝隙时不算离开 */
  .zy-tree-menu.is-open .zy-tree-stack::after { content: ""; position: absolute; left: 0; right: 0; top: 100%; height: var(--tree-gap); }
  .zy-tree-base, .zy-tree-item {
    appearance: none; position: relative; box-sizing: border-box; flex: 0 0 auto; cursor: pointer;
    width: var(--tree-cell); height: var(--tree-cell); margin: 0; padding: 0; border-radius: 999px;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
    color: var(--text); font-family: inherit; font-size: 0.7rem; font-weight: 700; line-height: 1.1; white-space: nowrap;
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
    -webkit-tap-highlight-color: transparent; touch-action: manipulation;
    transition: background .2s ease, color .2s ease, border-color .2s ease, transform .14s var(--ease-press, ease);
  }
  .zy-tree-base { z-index: 1; }
  .zy-tree-base, .zy-tree-item.active, .zy-tree-item.picked {
    background: var(--liquid-sheen), linear-gradient(var(--primary-soft), var(--primary-soft)), var(--liquid-bg-strong, var(--glass-bg));
  }
  .zy-tree-item.active, .zy-tree-item.picked, .zy-tree-menu.is-open .zy-tree-base { color: var(--primary-ink); border-color: var(--primary-border); }
  .zy-tree-base:active, .zy-tree-item:active { transform: scale(0.94); }
  .zy-tree-base:focus-visible, .zy-tree-item:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
  .zy-tree-menu svg { width: 19px; height: 19px; flex: none; margin: 0; pointer-events: none; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  .zy-tree-item.icon-only svg, .zy-tree-face > svg:only-child { width: 22px; height: 22px; }
  .zy-tree-item:disabled { cursor: not-allowed; color: var(--muted); }
  .zy-tree-item:disabled svg { opacity: 0.42; }
  .zy-tree-item.is-busy { cursor: progress; }
  .zy-tree-item.is-busy svg { opacity: 0.5; }
  .zy-tree-base-glyph { display: flex; align-items: center; justify-content: center; pointer-events: none; transition: opacity .16s ease; }
  .zy-tree-menu.is-dropping .zy-tree-base-glyph { opacity: 0; }
  .zy-tree-face { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; animation: zyTreeFace .2s ease; }
  .zy-tree-cat { width: 42px; height: 37px; }
  .cat-mirror { transform: scaleX(-1); }
  /* 角标：底座右上缘的状态圆点，与菜单项右上缘的业务角标 */
  .zy-tree-base .peer-dot, .zy-tree-base .adm-peer-dot, .zy-tree-base .p-base-dot {
    position: absolute; top: 2px; right: 2px; left: auto; z-index: 3; box-sizing: border-box; width: 12px; height: 12px; border-radius: 50%; pointer-events: none;
    background: var(--muted); box-shadow: 0 0 0 2px var(--surface); transition: background .2s ease, box-shadow .2s ease;
  }
  .zy-tree-base .peer-dot.hidden, .zy-tree-base .adm-peer-dot.hidden, .zy-tree-base .p-base-dot.hidden { display: none; }
  .zy-tree-base .peer-dot.ok, .zy-tree-base .adm-peer-dot.ok, .zy-tree-base .p-base-dot.ok { background: var(--ok); }
  .zy-tree-base .peer-dot.info, .zy-tree-base .adm-peer-dot.info, .zy-tree-base .p-base-dot.info { background: var(--info); }
  .zy-tree-base .peer-dot.warn, .zy-tree-base .adm-peer-dot.warn, .zy-tree-base .p-base-dot.warn { background: var(--warn); box-shadow: 0 0 0 2px var(--surface), 0 0 8px 1px var(--warn); }
  .zy-tree-base .peer-dot.err, .zy-tree-base .adm-peer-dot.err, .zy-tree-base .p-base-dot.err { background: var(--err); box-shadow: 0 0 0 2px var(--surface), 0 0 8px 1px var(--err); }
  .zy-tree-badge { position: absolute; top: -2px; right: -2px; z-index: 1; display: flex; pointer-events: none; }
  .p-tree-pill {
    --pill: var(--muted); display: inline-flex; align-items: center; box-sizing: border-box; height: 16px; padding: 0 5px; border-radius: 999px;
    font-size: 0.6rem; font-weight: 700; line-height: 1; white-space: nowrap; color: var(--pill);
    background: linear-gradient(color-mix(in srgb, var(--pill) 14%, transparent), color-mix(in srgb, var(--pill) 14%, transparent)), var(--surface);
    border: 1px solid color-mix(in srgb, var(--pill) 45%, transparent);
  }
  .p-tree-pill.err { --pill: var(--err); }
  .p-tree-pill.warn { --pill: var(--warn); }
  .p-tree-pill.info { --pill: var(--info); }
  /* 钉住按钮：栈与底座的兄弟节点，居中悬于展开栈正上方，始终落在底座所在的同一竖列内 */
  .zy-tree-pin {
    appearance: none; display: none; position: absolute; box-sizing: border-box; width: 36px; height: 36px; margin: 0; padding: 0;
    left: calc((var(--tree-cell) - 36px) / 2);
    bottom: calc(100% + var(--tree-count, 0) * (var(--tree-cell) + var(--tree-gap)) + 6px);
    align-items: center; justify-content: center; border-radius: 999px; cursor: pointer; color: var(--muted);
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
    animation: zyTreeFace .2s ease; transition: bottom .2s var(--ease-press, ease), color .2s ease, border-color .2s ease;
  }
  .zy-tree-menu.is-open.is-desktop-fine .zy-tree-pin { display: flex; }
  /* 透明桥接：覆盖钉住钮与栈顶之间的 6px 缝隙（含自身 1px 描边） */
  .zy-tree-pin::before { content: ""; position: absolute; top: 100%; height: 7px; left: calc((34px - var(--tree-cell)) / 2); width: var(--tree-cell); }
  .zy-tree-menu .zy-tree-pin svg { width: 16px; height: 16px; }
  .zy-tree-pin:hover { color: var(--primary-ink); }
  .zy-tree-pin:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
  .zy-tree-pin[aria-pressed="true"] { color: var(--primary); border-color: var(--primary-border); }
  .zy-tree-pin[aria-pressed="true"] .zy-tree-pin-fill { fill: currentColor; }
  .zy-tree-pin[data-pin-yielded="1"] svg { opacity: 0.45; }
  @media (max-width: 820px) { #admTreeMenu .zy-tree-pin { display: none !important; } }
  @media (max-width: 859px) { #portalTreeMenu .zy-tree-pin { display: none !important; } }
  @media (hover: none), (pointer: coarse) { .zy-tree-menu .zy-tree-pin { display: none !important; } }
  .zy-tree-stack.entering .zy-tree-item { animation: zyTreeIn .34s cubic-bezier(0.22, 1.25, 0.36, 1) backwards; animation-delay: calc(var(--i, 0) * 38ms); }
  .zy-tree-stack .zy-tree-item.leaving { pointer-events: none; animation: zyTreeOut .15s ease forwards; }
  .zy-tree-stack .zy-tree-item.picked { z-index: 2; pointer-events: none; animation: zyTreeDrop .24s cubic-bezier(0.3, 0.7, 0.2, 1) forwards; }
  @keyframes zyTreeFace { from { opacity: 0; } to { opacity: 1; } }
  @keyframes zyTreeIn { from { opacity: 0; transform: translateY(22px) scale(0.72); } to { opacity: 1; transform: none; } }
  @keyframes zyTreeOut { to { opacity: 0; transform: scale(0.86); } }
  @keyframes zyTreeDrop { to { transform: translateY(var(--drop, 0)); } }
  /* 矮视口（横屏手机）收紧格高，保证整列仍可完整展开 */
  @media (max-height: 460px) {
    .zy-tree-menu { --tree-cell: 44px; --tree-gap: 5px; }
    .zy-tree-base, .zy-tree-item { font-size: 0.62rem; gap: 1px; }
    .zy-tree-menu svg { width: 16px; height: 16px; }
    .zy-tree-cat { width: 34px; height: 30px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .zy-tree-menu, .zy-tree-base, .zy-tree-base-glyph, .zy-tree-item, .zy-tree-pin { transition: none; }
    .zy-tree-face, .zy-tree-pin, .zy-tree-stack .zy-tree-item, .zy-tree-stack.entering .zy-tree-item,
    .zy-tree-stack .zy-tree-item.leaving, .zy-tree-stack .zy-tree-item.picked { animation: none; }
  }
"""

TREE_MENU_SHARED_JS = """
(function initZyTreeMenuFactory() {
  const CENTER_PRIORITY = ['admin', 'contrib', 'user'];
  /* 『中心』全局唯一：归属已解锁终端中权限最高者 */
  window.resolveZyCenterOwner = function(terminals) {
    const list = typeof terminals === 'string' ? [terminals] : Array.from(terminals || []);
    const ids = list.map(id => String(id).replace(/^term-/, ''));
    return CENTER_PRIORITY.find(id => ids.includes(id)) || null;
  };

  const ICONS = {
    ops: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/>',
    save: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>',
    back: '<path d="M20 12H4M10 6l-6 6 6 6"/>',
  };
  const PIN_ICON = '<g transform="rotate(45 12 12)"><path d="M12 17v5"/><path class="zy-tree-pin-fill" d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></g>';
  const CAT_FACE = '<span class="cat-img zy-tree-cat cat-mirror" aria-hidden="true"></span>';
  const MODAL_OPEN = '.modal-bg.open, .p-modal-bg.open';
  const svg = inner => '<svg viewBox="0 0 24 24" aria-hidden="true">' + inner + '</svg>';
  const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
  const hasOpenModal = () => Boolean(document.querySelector(MODAL_OPEN));
  const reducedMotion = () => Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const resolveEl = ref => (typeof ref === 'string' ? document.getElementById(ref) : ref) || null;

  /* ---------- 钉住偏好：仅存本机，按 surface 与身份隔离；localStorage 不可写时退回会话内存 ---------- */
  const PIN_MIN_WIDTH = 1276;    /* 76px 左道 + 1172px 三列舞台 + 28px 右内边距 */
  const PIN_MIN_HEIGHT = 500;
  const LEAVE_MS = 300;          /* 须大于 240ms 的切层动画 */
  const HOVER_CLICK_MS = 320;
  const pinMemory = new Map();
  function readPin(key) {
    if (pinMemory.has(key)) return pinMemory.get(key);
    try { return localStorage.getItem(key) === '1'; } catch (e) { return false; }
  }
  function writePin(key, on) {
    try {
      if (on) localStorage.setItem(key, '1');
      else localStorage.removeItem(key);
      pinMemory.delete(key);
    } catch (e) {
      pinMemory.set(key, on);
    }
  }
  /* 任一可见实例处于有效钉住展开态时，页面主体为其让出左侧安全道 */
  const pinnedProbes = [];
  function syncPinnedFlag() {
    const root = document.documentElement;
    if (pinnedProbes.some(probe => probe())) root.dataset.zyTreePinnedOpen = '1';
    else delete root.dataset.zyTreePinnedOpen;
  }

  /*
   * 单点 N 级树菜单工厂（每个容器只创建一次）。
   * 节点：{ id, label, icon?, enabled?, children? | tab? | action? }，icon 为 SVG 内部标记，enabled: false 不渲染。
   * opts：
   *   menu / stack / base      元素或其 id
   *   nodes                    顶层节点数组，或返回该数组的函数
   *   getActiveTab()           当前业务页的 tab
   *   onSelect(node)           点击页面叶节点；未钉住时菜单已先行收起
   *   onAction(node, btn)      点击动作节点，可返回 Promise；完成前显示忙碌，完成后收起
   *   onRefresh() / onSave()   底部操作；未钉住时菜单已先行收起
   *   canSave() / isBusy()     动态可用性；saveDisabled: true 或未提供 canSave 时，保存常驻置灰
   *   opIds                    { refresh, save, back } 操作按钮的可选 id
   *   getIcon(node) / getTitle(node) / getItemBadgeHtml(node)   可选；角标返回可信 HTML 或空值
   *   idleMs                   闲置半隐时长，默认 4500
   *   surface                  'admin' | 'portal'，钉住偏好的存储分区
   *   surfaceBreakpoint        桌面断点（820 / 859），视口宽于它才启用悬停与钉住
   *   pinScope()               当前身份（'admin:global' / 'user:u_xxxx'）；返回空串时钉住只在本次会话内有效，不落盘
   */
  window.createZyTreeMenu = function(opts) {
    const menu = resolveEl(opts.menu);
    const stack = resolveEl(opts.stack);
    const base = resolveEl(opts.base);
    if (!menu || !stack || !base) {
      const noop = () => {};
      return { open: noop, collapse: noop, reset: noop, resetIdle: noop, syncOps: noop, render: noop, isOpen: () => false,
        syncActive: noop, syncIdentity: noop, isPinnedPref: () => false, isPinnedOpen: () => false, setPinnedPref: noop };
    }
    const idleMs = opts.idleMs || 4500;
    const opIds = opts.opIds || {};
    const prefix = menu.id.replace(/TreeMenu$/, '') || 'zy';
    const surface = opts.surface || (prefix === 'adm' ? 'admin' : prefix);
    const surfaceBreakpoint = opts.surfaceBreakpoint || (surface === 'admin' ? 820 : 859);
    const mqlFine = window.matchMedia ? window.matchMedia('(hover: hover) and (pointer: fine)') : null;
    /* menuPath 只描述菜单浏览位置，与当前业务页互不影响；gen 递增后，旧动画定时器全部作废 */
    const state = { open: false, ops: false, animating: false, pending: false, menuPath: [], gen: 0, idleTimer: 0,
      hovering: false, shifted: false, hoverOpenedAt: 0, leaveTimer: 0, scope: '', pinPref: false, tempCollapsed: false, held: false };
    const pointer = { x: null, y: null };
    let lastPointerType = '';
    let glyphHtml = null;

    /* 钉住钮必须是 menu 的直接子节点：栈内只允许出现导航与操作项 */
    const pin = document.getElementById(`${prefix}TreePinBtn`) || document.createElement('button');
    pin.type = 'button';
    pin.className = 'zy-tree-pin';
    pin.id = `${prefix}TreePinBtn`;
    pin.setAttribute('aria-label', '钉住菜单');
    pin.innerHTML = svg(PIN_ICON);
    menu.insertBefore(pin, stack);

    /* ---------- 钉住状态 ---------- */
    const desktopWide = () => window.innerWidth > surfaceBreakpoint;
    const desktopFine = () => window.innerWidth > surfaceBreakpoint && Boolean((mqlFine && mqlFine.matches) || lastPointerType === 'mouse');
    const canHoldPin = () => desktopFine() && document.documentElement.clientWidth >= PIN_MIN_WIDTH && window.innerHeight >= PIN_MIN_HEIGHT;
    const effectivePinned = () => Boolean(state.pinPref && !state.tempCollapsed && canHoldPin());
    const isPinnedOpen = () => state.open && effectivePinned();
    const keepAlive = () => state.hovering || effectivePinned() || state.animating || state.pending || Boolean(menu.querySelector(':focus-visible'));
    const pinKey = scope => `zy_tree_pin|${surface}|${scope}`;
    function readScope() {
      const scope = typeof opts.pinScope === 'function' ? String(opts.pinScope() || '') : '';
      return scope === 'user:anon' ? '' : scope;
    }
    function loadPin() {
      state.scope = readScope();
      state.pinPref = Boolean(state.scope) && readPin(pinKey(state.scope));
    }
    function syncPin() {
      const yielded = state.pinPref && !canHoldPin();
      pin.setAttribute('aria-pressed', String(state.pinPref));
      if (yielded) pin.dataset.pinYielded = '1';
      else delete pin.dataset.pinYielded;
      pin.title = yielded ? '已开启钉住（当前窗口较窄已自动让位）' : (state.pinPref ? '取消钉住' : '钉住菜单');
      syncPinnedFlag();
    }
    /* 视口、指针或身份变化后重新判定：够宽则恢复常驻，刚失去条件则自动让位 */
    function syncViewport() {
      const holds = canHoldPin();
      const yielding = state.held && !holds && state.pinPref && state.open;
      state.held = holds;
      menu.classList.toggle('is-desktop-fine', desktopFine());
      if (effectivePinned()) open();
      else if (yielding) {
        if (keepAlive()) armLeave();
        else collapse();
      }
      syncPin();
    }
    function setPinnedPref(on) {
      state.pinPref = Boolean(on);
      state.tempCollapsed = false;
      /* 写入前重读身份，避免用过期的 scope 覆盖上一账号的偏好 */
      state.scope = readScope();
      if (state.scope) writePin(pinKey(state.scope), state.pinPref);
      syncViewport();
      if (!state.pinPref) armLeave();
    }
    /* 登录或切换成员后重读偏好；身份变化时不沿用上一身份的展开状态 */
    function syncIdentity() {
      if (readScope() !== state.scope) {
        loadPin();
        state.tempCollapsed = false;
        if (state.open && !effectivePinned()) close(true);
      } else if (state.scope) {
        state.pinPref = readPin(pinKey(state.scope));
      }
      syncViewport();
    }

    /* ---------- 树与路径 ---------- */
    const roots = () => (typeof opts.nodes === 'function' ? opts.nodes() : opts.nodes) || [];
    const kidsOf = node => ((node ? node.children : roots()) || []).filter(n => n.enabled !== false);
    /* 只有一个可用终端时锁定在该终端内，不开放第 0 层 */
    function minDepth() {
      const topEnabled = kidsOf(null);
      return topEnabled.length <= 1 ? 1 : 0;
    }
    const nodeAt = path => path.reduce((node, id) => kidsOf(node).find(n => n.id === id) || node, null);
    function pathToTab(tab, node, trail) {
      for (const n of kidsOf(node)) {
        if (n.tab && n.tab === tab) return trail;
        const hit = n.children ? pathToTab(tab, n, trail.concat(n.id)) : null;
        if (hit) return hit;
      }
      return null;
    }
    const activeTab = () => (typeof opts.getActiveTab === 'function' ? opts.getActiveTab() : null);
    const activePath = () => pathToTab(activeTab(), null, []);
    const homePath = () => activePath() || kidsOf(null).slice(0, minDepth()).map(n => n.id);
    /* 节点可能在运行期被停用：路径中断时退回仍有效的上层 */
    function trimPath() {
      const valid = [];
      let node = null;
      for (const id of state.menuPath) {
        node = kidsOf(node).find(n => n.id === id);
        if (!node) break;
        valid.push(id);
      }
      state.menuPath = valid.length < minDepth() ? homePath() : valid;
    }

    /* ---------- 渲染 ---------- */
    const isBusy = () => Boolean(typeof opts.isBusy === 'function' && opts.isBusy());
    const canSave = () => opts.saveDisabled !== true && typeof opts.canSave === 'function' && Boolean(opts.canSave());
    function opDisabled(op) {
      if (op === 'back') return state.menuPath.length <= minDepth();
      if (op === 'save') return isBusy() || !canSave();
      return op === 'refresh' && isBusy();
    }
    function opHtml(op, i, label) {
      const off = opDisabled(op);
      return '<button type="button" role="menuitem" class="zy-tree-item icon-only" style="--i:' + i + '"'
        + (opIds[op] ? ' id="' + esc(opIds[op]) + '"' : '')
        + ' data-tree-op="' + op + '" aria-label="' + label + '" title="' + label + '" aria-disabled="' + off + '"' + (off ? ' disabled' : '')
        + '>' + svg(ICONS[op]) + '</button>';
    }
    function nodeFace(node) {
      const icon = node.icon || (typeof opts.getIcon === 'function' ? opts.getIcon(node) : '');
      return (icon ? svg(icon) : '') + '<span>' + esc(node.label) + '</span>';
    }
    function nodeHtml(node, i, trail) {
      const active = node.tab ? node.tab === activeTab() : trail.includes(node.id);
      const title = (typeof opts.getTitle === 'function' && opts.getTitle(node)) || node.label;
      const badge = typeof opts.getItemBadgeHtml === 'function' ? opts.getItemBadgeHtml(node) : '';
      return '<button type="button" role="menuitem" class="zy-tree-item' + (active ? ' active' : '') + '" style="--i:' + i + '"'
        + ' data-tree-node="' + esc(node.id) + '" title="' + esc(title) + '"'
        + (node.tab ? ' data-mtab="' + esc(node.tab) + '"' + (active ? ' aria-current="page"' : '') : (node.children ? ' aria-haspopup="menu"' : ''))
        + '>' + nodeFace(node) + (badge ? '<span class="zy-tree-badge" aria-hidden="true">' + badge + '</span>' : '') + '</button>';
    }
    /* DOM 自上而下排列；--i 从底部起算，保证自下而上错峰展开 */
    function stackHtml() {
      if (state.ops) return opHtml('back', 2, '返回上一级') + opHtml('save', 1, '保存当前页') + opHtml('refresh', 0, '刷新当前页');
      const kids = kidsOf(nodeAt(state.menuPath));
      const trail = activePath() || [];
      return kids.map((n, i) => nodeHtml(n, kids.length - i, trail)).join('') + opHtml('ops', 0, '页面操作与返回');
    }
    /* 只更新内层图标元素：底座内的异常角标是它的兄弟节点，绝不能被整体重写 */
    function drawGlyph() {
      let glyph = base.querySelector('.zy-tree-base-glyph');
      if (!glyph) {
        glyph = document.createElement('span');
        glyph.className = 'zy-tree-base-glyph';
        glyph.setAttribute('aria-hidden', 'true');
        base.prepend(glyph);
        glyphHtml = null;
      }
      const node = state.open && !state.ops ? nodeAt(state.menuPath) : null;
      const face = state.open && state.ops ? svg(ICONS.ops) : (node ? nodeFace(node) : CAT_FACE);
      if (face === glyphHtml) return;
      glyphHtml = face;
      glyph.innerHTML = '<span class="zy-tree-face">' + face + '</span>';
    }
    function labelBase() {
      base.setAttribute('aria-expanded', String(state.open));
      base.setAttribute('aria-label', !state.open ? '打开导航菜单' : (state.ops ? '返回当前菜单' : '收起导航菜单'));
      stack.setAttribute('aria-hidden', String(!state.open));
    }
    function syncAria() {
      // 栈内容即将被替换或隐藏，先把键盘焦点交还底座；收起时钉住钮同样会消失
      const focused = document.activeElement;
      if (stack.contains(focused) || (!state.open && pin === focused)) base.focus({ preventScroll: true });
      labelBase();
    }
    function syncOps() {
      const busy = isBusy();
      stack.querySelectorAll('[data-tree-op]').forEach(btn => {
        const op = btn.dataset.treeOp;
        if (op === 'ops') return;
        const off = opDisabled(op);
        btn.disabled = off;
        btn.setAttribute('aria-disabled', String(off));
        if (op === 'back') return;
        btn.setAttribute('aria-busy', String(busy));
        btn.classList.toggle('is-busy', busy);
        if (op === 'save') btn.title = canSave() ? '保存当前页' : '当前页无需保存';
      });
    }
    function draw() {
      trimPath();
      drawGlyph();
      stack.innerHTML = stackHtml();
      menu.style.setProperty('--tree-count', stack.children.length);
      syncOps();
    }
    /* 切换层级：旧节点淡出，picked 下滑落入底座，随后子项自下而上展开 */
    function transition(picked) {
      const gen = ++state.gen;
      const wasOpen = menu.classList.contains('is-open');
      menu.classList.add('is-open');
      syncAria();
      const commit = () => {
        if (gen !== state.gen) return;
        state.animating = false;
        menu.classList.remove('is-dropping');
        stack.classList.add('entering');
        draw();
      };
      if (!wasOpen || !stack.children.length || reducedMotion()) { commit(); return; }
      state.animating = true;
      stack.classList.remove('entering');
      for (const el of stack.children) if (el !== picked) el.classList.add('leaving');
      if (picked) {
        // offset 系列不受进行中的 transform 影响，连点时落点仍准确
        const from = stack.offsetTop + picked.offsetTop + picked.offsetHeight / 2;
        picked.style.setProperty('--drop', (base.offsetTop + base.offsetHeight / 2 - from) + 'px');
        picked.classList.add('picked');
        menu.classList.add('is-dropping');
      }
      setTimeout(commit, picked ? 240 : 150);
    }
    /* 数据变化后的就地重绘：不播放动画，并保留键盘焦点；切层动画进行中由其收尾统一绘制 */
    function render() {
      if (!state.open) { drawGlyph(); return; }
      if (state.animating) return;
      const focused = stack.contains(document.activeElement) ? document.activeElement : null;
      const key = focused && focused.matches(':focus-visible') && (focused.dataset.treeNode || focused.dataset.treeOp);
      // 鼠标点击留下的焦点先交还底座；重绘后再聚焦会被浏览器当成键盘焦点，导致移开鼠标也不收起
      if (focused && !key) base.focus({ preventScroll: true });
      stack.classList.remove('entering');
      draw();
      if (!key) return;
      const next = Array.from(stack.children).find(el => !el.disabled && (el.dataset.treeNode || el.dataset.treeOp) === key);
      (next || base).focus({ preventScroll: true });
    }
    /* 业务页已切换：展开中的菜单回到该页所在层级并刷新高亮 */
    function syncActive() {
      if (state.open) {
        state.ops = false;
        state.menuPath = homePath();
        labelBase();
      }
      render();
      syncOps();
      syncViewport();
    }

    /* ---------- 展开、收起与闲置半隐 ---------- */
    function open() {
      if (state.open) return;
      clearTimeout(state.leaveTimer);
      state.open = true;
      state.ops = false;
      state.tempCollapsed = false;
      state.menuPath = homePath();
      resetIdle();
      transition(null);
      syncPin();
    }
    function close(instant) {
      const gen = ++state.gen;
      clearTimeout(state.leaveTimer);
      state.open = false;
      state.ops = false;
      state.animating = false;
      state.hoverOpenedAt = 0;
      if (state.shifted) state.hovering = state.shifted = false;
      syncAria();
      menu.classList.remove('is-open', 'is-dropping');
      stack.classList.remove('entering');
      drawGlyph();
      if (instant || reducedMotion()) {
        stack.innerHTML = '';
      } else {
        for (const el of stack.children) el.classList.add('leaving');
        setTimeout(() => { if (gen === state.gen) stack.innerHTML = ''; }, 170);
      }
      resetIdle();
      syncPin();
    }
    /* 有效钉住时的收起只是本轮暂时收起，不改动钉住偏好；下次展开即恢复常驻 */
    function collapse() {
      if (!state.open) return;
      if (effectivePinned()) state.tempCollapsed = true;
      close(false);
    }
    /* 菜单外点击、选页等顺带收起：钉住期间保持常驻 */
    function dismiss() { if (!effectivePinned()) collapse(); }
    /* 会话切换时使用：立即收起、清空浏览路径，并按新身份重读钉住偏好 */
    function reset() {
      close(true);
      /* close 会重新武装闲置计时；复位后不得残留任何计时器或半隐态，由下次进入门户时重新计时 */
      clearTimeout(state.idleTimer);
      state.idleTimer = 0;
      clearTimeout(state.leaveTimer);
      state.leaveTimer = 0;
      menu.classList.remove('is-peeking');
      state.menuPath = [];
      state.hovering = false;
      state.tempCollapsed = false;
      loadPin();
      syncPin();
    }
    /* 收起后闲置贴边半隐；任一弹窗打开期间暂停，弹窗关闭后重新计时 */
    function resetIdle() {
      clearTimeout(state.idleTimer);
      menu.classList.remove('is-peeking');
      if (state.open) return;
      state.idleTimer = setTimeout(() => {
        if (hasOpenModal()) resetIdle();
        else menu.classList.add('is-peeking');
      }, idleMs);
    }

    /* ---------- 鼠标悬停唤醒与离开收起 ---------- */
    function armLeave() {
      clearTimeout(state.leaveTimer);
      if (!state.open) return;
      state.leaveTimer = setTimeout(() => {
        if (!state.open) return;
        if (!keepAlive()) collapse();
        // 仅被动画或进行中的动作挡住时，稍后再判定一次
        else if (!state.hovering && (state.animating || state.pending)) armLeave();
      }, LEAVE_MS);
    }
    function hoverIn() {
      clearTimeout(state.leaveTimer);
      state.hovering = true;
      state.shifted = false;
      if (state.open) return;
      open();
      state.hoverOpenedAt = Date.now();
    }
    function hoverOut() {
      state.hovering = state.shifted = false;
      if (desktopWide()) armLeave();
    }
    const isMouse = e => e.pointerType === 'mouse';
    /* 菜单切层、滑出会让元素在静止的鼠标下移动，浏览器随之补发进出事件；坐标未变即不是用户的动作 */
    const isStill = e => e.clientX === pointer.x && e.clientY === pointer.y;
    menu.addEventListener('pointerenter', e => {
      if (isMouse(e) && desktopWide() && !e.buttons && (state.open || !isStill(e))) hoverIn();
    });
    menu.addEventListener('pointerleave', e => {
      if (!isMouse(e)) return;
      if (state.open && e.relatedTarget && isStill(e)) state.shifted = true;
      else hoverOut();
    });
    function trackPointer(e) {
      if (e.pointerType !== lastPointerType) {
        lastPointerType = e.pointerType;
        syncViewport();
      }
      if (!isMouse(e)) return;
      pointer.x = e.clientX;
      pointer.y = e.clientY;
      if (!state.hovering || state.shifted) {
        if (menu.contains(e.target)) {
          if (e.type === 'pointerdown') state.hovering = true;
          else if (desktopWide() && !e.buttons) hoverIn();
        } else if (state.shifted && e.clientX > menu.getBoundingClientRect().right) {
          // 切层后栈变矮时，鼠标仍在菜单竖列内移动不算离开
          hoverOut();
        }
      }
    }
    window.addEventListener('pointermove', trackPointer, { capture: true, passive: true });
    window.addEventListener('pointerdown', trackPointer, { capture: true, passive: true });

    /* ---------- 交互 ---------- */
    function runOp(op, btn) {
      if (op === 'ops') {
        state.ops = true;
        transition(btn);
      } else if (op === 'back') {
        if (opDisabled('back')) return;
        state.menuPath = state.menuPath.slice(0, -1);
        state.ops = false;
        transition(null);
      } else {
        const fn = op === 'save' ? opts.onSave : opts.onRefresh;
        if (opDisabled(op)) { syncOps(); return; }
        if (effectivePinned()) {
          state.ops = false;
          transition(null);
        } else {
          collapse();
        }
        if (typeof fn === 'function') fn();
      }
    }
    async function runAction(node, btn) {
      if (state.pending || typeof opts.onAction !== 'function') return;
      const gen = state.gen;
      state.pending = true;
      btn.classList.add('is-busy');
      btn.setAttribute('aria-busy', 'true');
      try {
        await opts.onAction(node, btn);
      } catch (e) {
        console.error(e);
      } finally {
        state.pending = false;
        btn.classList.remove('is-busy');
        btn.removeAttribute('aria-busy');
        // 等待期间用户已自行操作菜单时，不再强制收起
        if (gen === state.gen) dismiss();
      }
    }
    stack.addEventListener('click', e => {
      const btn = e.target.closest('.zy-tree-item');
      if (!btn || btn.disabled || !state.open || btn.matches('.leaving, .picked')) return;
      if (btn.dataset.treeOp) { runOp(btn.dataset.treeOp, btn); return; }
      const node = kidsOf(nodeAt(state.menuPath)).find(n => n.id === btn.dataset.treeNode);
      if (!node) return;
      if (node.action) {
        runAction(node, btn);
      } else if (node.children) {
        // 父级节点只展开下一层，绝不切换业务页
        state.menuPath = state.menuPath.concat(node.id);
        transition(btn);
      } else if (node.tab) {
        dismiss();
        if (typeof opts.onSelect === 'function') opts.onSelect(node);
        if (state.open) syncActive();
      }
    });
    base.addEventListener('click', () => {
      if (!state.open) { open(); return; }
      // 悬停刚自动展开，紧随其后的点击本意是打开而非收起
      if (Date.now() - state.hoverOpenedAt < HOVER_CLICK_MS) return;
      if (!state.ops) { collapse(); return; }
      state.ops = false;
      transition(null);
    });
    pin.addEventListener('click', e => {
      // 桥接热区属于按钮的伪元素，落在缝隙里的点击不算点中图钉
      if (e.detail && e.clientY > pin.getBoundingClientRect().bottom) return;
      setPinnedPref(!state.pinPref);
    });
    menu.addEventListener('keydown', e => {
      if (!state.open || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
      const stops = Array.from(stack.querySelectorAll('.zy-tree-item:not(:disabled):not(.leaving):not(.picked)')).concat(base);
      const at = stops.indexOf(document.activeElement);
      e.preventDefault();
      stops[(at + (e.key === 'ArrowUp' ? -1 : 1) + stops.length) % stops.length].focus({ preventScroll: true });
    });
    /* 捕获阶段先于页面自身的 Escape 处理判断弹窗，避免同一次按键既关弹窗又收菜单 */
    window.addEventListener('keydown', e => {
      if (e.key === 'Escape' && !hasOpenModal() && !document.querySelector('.zy-panel-acts.is-act-open')) collapse();
    }, true);
    /* 点击重绘会让 e.target 脱离文档，统一用 composedPath 判断是否点在组件外 */
    const dismissOutside = e => { if (!e.composedPath().includes(menu)) dismiss(); };
    document.addEventListener('pointerdown', dismissOutside);
    document.addEventListener('click', dismissOutside);

    window.addEventListener('resize', syncViewport);
    if (mqlFine && mqlFine.addEventListener) mqlFine.addEventListener('change', syncViewport);

    pinnedProbes.push(() => isPinnedOpen() && menu.getClientRects().length > 0);
    loadPin();
    syncAria();
    drawGlyph();
    resetIdle();
    syncPin();
    // 等页面脚本全部就绪后再恢复钉住常驻，避免回调读到尚未初始化的页面状态
    Promise.resolve().then(syncViewport);
    return { open, collapse, reset, resetIdle, syncOps, render, isOpen: () => state.open,
      syncActive, syncIdentity, isPinnedPref: () => state.pinPref, isPinnedOpen, setPinnedPref };
  };
})();
"""

# Shared equal-height panel deck.  Kept out of THEME_SHARED_CSS / THEME_WIDGET_JS for the same
# reason as the tree menu: /login must not carry any panel code.  Markup contract:
#   .zy-deck-host > .zy-deck[data-surface][data-page-id]
#     > .card.zy-panel[data-panel-id][data-panel-code][data-default-pin] > .zy-panel-head + .zy-panel-body > .zy-panel-flow
# data-panel-id keys the stored preference; data-panel-code ("{surface}.{page_id}.{01..K}") only fixes the position.
PANEL_DECK_SHARED_CSS = """
  /* ==================== Shared panel deck (Liquid Glass) ==================== */
  /* 高度变化由脚本按面板头位置补偿，关闭浏览器自带滚动锚定以免重复修正 */
  .zy-deck-host { container-type: inline-size; container-name: zy-deck-host; width: 100%; overflow-anchor: none; }
  .zy-deck { display: flex; flex-wrap: wrap; justify-content: center; align-items: flex-start; gap: 16px; width: 100%; }
  /* 基础态即单列自然高度，多列等高只在容器足够宽时启用 */
  .zy-panel { flex: 1 1 100%; width: 100%; min-width: 0; box-sizing: border-box; }
  .zy-deck > .zy-panel { margin: 0; padding: 0; }
  .zy-panel-head {
    flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 10px;
    min-height: 54px; padding: 10px 12px 8px 16px; box-sizing: border-box;
  }
  .zy-panel .zy-panel-head h3 { flex: 1; min-width: 0; margin: 0; }
  .zy-panel-body { flex: 1; min-height: 0; overflow-y: auto; padding: 4px 16px 16px; box-sizing: border-box; }
  .zy-panel-foot { flex-shrink: 0; padding: 10px 16px 14px; }
  .zy-panel-flow { min-height: 100%; display: flex; flex-direction: column; justify-content: space-evenly; gap: 12px; }
  .zy-panel-flow > * { flex-shrink: 0; }

  /* 图1 收纳激活器：纯图标，收起时一枚，展开时原位换成两枚 */
  .zy-panel-acts { flex: none; display: inline-flex; align-items: center; gap: 6px; }
  .zy-act-btn {
    appearance: none; position: relative; box-sizing: border-box; flex: none; width: 32px; height: 32px; margin: 0; padding: 0;
    display: inline-flex; align-items: center; justify-content: center; border-radius: 50%; cursor: pointer; color: var(--muted);
    background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface-low)); border: 1px solid var(--glass-border);
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom);
    -webkit-tap-highlight-color: transparent; touch-action: manipulation;
    transition: background .2s ease, color .2s ease, border-color .2s ease, transform .14s var(--ease-press, ease);
  }
  .zy-act-btn:hover:not(:disabled) { color: var(--primary-ink); border-color: var(--primary-border); background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface)); }
  .zy-act-btn:active:not(:disabled) { transform: scale(0.94); }
  .zy-act-btn:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
  .zy-act-btn:disabled { opacity: 0.4; cursor: not-allowed; }
  .zy-act-glyph { position: relative; display: block; width: 20px; height: 20px; pointer-events: none; }
  .zy-act-glyph svg {
    display: block; width: 20px; height: 20px; margin: 0; stroke: currentColor; fill: none;
    stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
  }
  /* 右下角缺口用渐变遮罩挖出，不依赖带 id 的 SVG 遮罩，多面板同页不会重复 id */
  .zy-act-hub .zy-act-glyph svg {
    -webkit-mask-image: radial-gradient(circle at 16px 16px, transparent 4.2px, #000 4.7px);
    mask-image: radial-gradient(circle at 16px 16px, transparent 4.2px, #000 4.7px);
  }
  .zy-act-dot { position: absolute; left: 13.5px; top: 13.5px; width: 5px; height: 5px; border-radius: 50%; background: var(--muted); opacity: 0.6; }
  .zy-act-hub, .zy-panel-acts.is-act-open .zy-act-pin, .zy-panel-acts.is-act-open .zy-act-temp { display: inline-flex; }
  .zy-act-pin, .zy-act-temp, .zy-panel-acts.is-act-open .zy-act-hub { display: none; }
  .zy-panel.is-temp-open .zy-act-hub, .zy-panel.is-pinned .zy-act-hub,
  .zy-panel.is-pinned .zy-act-pin, .zy-panel.is-temp-open .zy-act-temp { color: var(--primary); border-color: var(--primary-border); }
  .zy-panel.is-temp-open .zy-act-dot { background: var(--primary); opacity: 1; }
  .zy-panel.is-pinned .zy-act-dot { background: var(--text); opacity: 1; }
  .zy-panel.is-pinned .zy-act-hub .zy-act-fill, .zy-panel.is-pinned .zy-act-pin .zy-act-fill { fill: currentColor; }
  .zy-act-temp .zy-act-in, .zy-panel.is-temp-open .zy-act-temp .zy-act-out { display: none; }
  .zy-panel.is-temp-open .zy-act-temp .zy-act-in { display: inline; }

  /* 真多列：窄态与横向展开态共用同一高度；--zy-order 由脚本写入，未展开在上、展开在下 */
  @container zy-deck-host (min-width: 728px) {
    .zy-panel {
      flex: 0 1 clamp(356px, calc((100% - 32px) / 3), 380px); width: clamp(356px, calc((100% - 32px) / 3), 380px); max-width: 380px;
      height: clamp(440px, 54dvh, 560px); display: flex; flex-direction: column; order: var(--zy-order, 0);
      container-type: inline-size; container-name: zy-panel;
    }
    .zy-panel.is-temp-open, .zy-panel.is-pinned {
      flex: 1 1 100%; width: 100%; max-width: 100%; height: clamp(440px, 54dvh, 560px);
    }
  }

  /* 单列回退：必须位于多列规则之后。只改呈现，已存的固定偏好保持不变 */
  @container zy-deck-host (max-width: 727px) {
    .zy-panel, .zy-panel.is-temp-open, .zy-panel.is-pinned { flex: 1 1 100%; width: 100%; max-width: none; height: auto !important; order: 0 !important; }
    .zy-panel-body { overflow-y: visible; }
    .zy-panel-acts { display: none !important; }
  }
  @media (max-width: 820px) {
    [data-surface="admin"] .zy-panel, [data-surface="admin"] .zy-panel.is-temp-open, [data-surface="admin"] .zy-panel.is-pinned {
      flex: 1 1 100%; width: 100%; max-width: none; height: auto !important; order: 0 !important;
    }
    [data-surface="admin"] .zy-panel-body { overflow-y: visible; }
    [data-surface="admin"] .zy-panel-acts { display: none !important; }
  }
  @media (max-width: 859px) {
    [data-surface="portal"] .zy-panel, [data-surface="portal"] .zy-panel.is-temp-open, [data-surface="portal"] .zy-panel.is-pinned {
      flex: 1 1 100%; width: 100%; max-width: none; height: auto !important; order: 0 !important;
    }
    [data-surface="portal"] .zy-panel-body { overflow-y: visible; }
    [data-surface="portal"] .zy-panel-acts { display: none !important; }
  }
  @media (prefers-reduced-motion: reduce) { .zy-act-btn { transition: none; } }
"""

PANEL_DECK_SHARED_JS = """
(function initZyPanelDeckEngine() {
  /* ---------- 固定偏好：-1 跟随出厂默认，0 明确不固定，1 明确固定 ---------- */
  const PREF_PREFIX = 'zy_layout_pref';
  const memory = new Map();
  /* 孤立代理项会让 encodeURIComponent 抛 URIError，逐字符编码并以 U+FFFD 代替 */
  const encPart = v => {
    const text = String(v == null ? '' : v);
    try { return encodeURIComponent(text); } catch (e) {}
    return Array.from(text, ch => {
      try { return encodeURIComponent(ch); } catch (e) { return '%EF%BF%BD'; }
    }).join('');
  };
  const joinKey = parts => parts.map(encPart).join('|');
  const prefKey = (surface, subjectKey, pageId, panelId) => joinKey([PREF_PREFIX, surface, subjectKey, pageId, panelId]);
  /* 仅后台全局主体与后端签发的门户主体可落盘；匿名或无效主体只留在本次会话内存 */
  const canPersist = (surface, subjectKey) =>
    (surface === 'admin' && subjectKey === 'admin:global')
    || (surface === 'portal' && /^user:u_[0-9a-f]{16}$/.test(String(subjectKey || '')));
  const cleanMode = v => (v === 1 || v === '1' ? 1 : (v === 0 || v === '0' ? 0 : -1));

  /* ---------- 本地缓存：localStorage 优先，不可写时退回本次会话内存（null 表示已删除） ---------- */
  const storeRead = key => {
    if (memory.has(key)) return memory.get(key);
    try { return localStorage.getItem(key); } catch (e) { return null; }
  };
  const storeWrite = (key, text) => {
    try { localStorage.setItem(key, text); memory.delete(key); } catch (e) { memory.set(key, text); }
  };
  const storeRemove = key => {
    try { localStorage.removeItem(key); memory.delete(key); } catch (e) { memory.set(key, null); }
  };
  const isCount = (v, min) => Number.isSafeInteger(v) && v >= min;
  const parseJson = text => {
    try { return JSON.parse(text); } catch (e) { return null; }
  };
  /* 主体屏障 (gen, epoch)：代际或重置纪元不同的单卡记录一律失效 */
  const barrierKey = (surface, subjectKey) => joinKey(['zy_layout_barrier', surface, subjectKey]);
  const sameBarrier = (a, b) => Boolean(a && b) && a.gen === b.gen && a.epoch === b.epoch;
  const compareBarrier = (a, b) => a.gen - b.gen || a.epoch - b.epoch;
  /* 初代未重置态：只有此时，屏障未知的历史点击才可能仍然有效 */
  const isPristine = b => b.gen === 1 && b.epoch === 0;
  function readBarrier(surface, subjectKey) {
    const b = parseJson(storeRead(barrierKey(surface, subjectKey)));
    return b && isCount(b.gen, 1) && isCount(b.epoch, 0) ? { gen: b.gen, epoch: b.epoch } : null;
  }
  /* 单卡记录两种形态：V2.8.1 遗留纯 "0" / "1"（无屏障信息），或带屏障与云端版本的 JSON；rev 为 0 表示尚未获云端确认 */
  function readRecord(key) {
    const text = storeRead(key);
    if (text === '0' || text === '1') return { legacy: true, mode: Number(text) };
    const r = text ? parseJson(text) : null;
    if (!r || ![-1, 0, 1].includes(r.mode) || !isCount(r.gen, 1) || !isCount(r.epoch, 0) || !isCount(r.rev, 0)) return null;
    return { legacy: false, mode: r.mode, gen: r.gen, epoch: r.epoch, rev: r.rev };
  }
  function writeRecord(key, mode, barrier, rev) {
    storeWrite(key, JSON.stringify({ v: 2, mode, gen: barrier.gen, epoch: barrier.epoch, rev }));
  }
  /* 列出某主体在本机的全部单卡记录 */
  function listRecords(surface, subjectKey) {
    const prefix = joinKey([PREF_PREFIX, surface, subjectKey]) + '|';
    const keys = new Set(memory.keys());
    try {
      for (let i = 0; i < localStorage.length; i += 1) keys.add(localStorage.key(i));
    } catch (e) {}
    const out = [];
    keys.forEach(key => {
      if (typeof key !== 'string' || !key.startsWith(prefix) || storeRead(key) === null) return;
      const parts = key.slice(prefix.length).split('|');
      try {
        out.push({ key, pageId: decodeURIComponent(parts[0]), panelId: decodeURIComponent(parts[1] || ''), record: readRecord(key) });
      } catch (e) {}
    });
    return out;
  }

  /* ---------- 云端同步：乐观写本地，防抖批量上行，静默拉取对齐 ---------- */
  const SYNC_ENDPOINTS = new Map([
    ['portal', '/api/portal/layout-prefs'],
    ['admin', '/__zy/admin/layout-prefs'],
  ]);
  const SYNC_ID = /^[a-z0-9][a-z0-9_-]{1,47}$/;
  const PUSH_DELAY_MS = 150;
  const PULL_GAP_MS = 5000;
  const PUSH_MAX_ITEMS = 64;
  const transports = new Map();
  /* surface -> 当前会话的同步状态；中止或换号时整体换新，迟到响应凭对象身份判定作废 */
  const syncStates = new Map();
  function abortSync(surface) {
    const st = syncStates.get(surface);
    if (!st) return;
    syncStates.delete(surface);
    clearTimeout(st.timer);
    st.timer = 0;
    st.dirty.clear();
    st.aborters.forEach(ctrl => { try { ctrl.abort(); } catch (e) {} });
    st.aborters.clear();
  }
  function syncStateOf(surface) {
    const subject = window.ZyLayoutPrefs.subjectKey(surface);
    const known = syncStates.get(surface);
    if (known && known.subject === subject) return known;
    abortSync(surface);
    const st = {
      subject,
      dirty: new Map(),        /* 单卡键 -> { pageId, panelId, mode, barrier }，含在途未确认项 */
      timer: 0,
      writing: false,
      again: false,
      seeding: false,
      seedOff: false,
      pulling: null,
      pulledAt: 0,
      resetting: null,
      aborters: new Set(),
    };
    syncStates.set(surface, st);
    return st;
  }
  const isLive = (surface, st) => syncStates.get(surface) === st && window.ZyLayoutPrefs.subjectKey(surface) === st.subject;
  /* 请求本身被服务端判定无效时放弃该批，避免反复重发；其余失败留待下次拉取成功后再补推 */
  const isRejected = status => [400, 409, 413, 422].includes(status);

  /* 传输适配器与 fetch 同参 (url, init)，可返回 Response 或已解析的 JSON；任何异常都折算为失败结果，绝不外抛 */
  async function syncRequest(surface, st, method, path, body) {
    const init = { method, cache: 'no-store', headers: { 'Accept': 'application/json' } };
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    if (ctrl) {
      init.signal = ctrl.signal;
      st.aborters.add(ctrl);
    }
    if (body) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
      init.keepalive = true;
    }
    try {
      const url = SYNC_ENDPOINTS.get(surface) + path;
      const custom = transports.get(surface);
      const res = await (custom ? custom(url, init) : fetch(url, init));
      let status = 200;
      let data = res;
      if (res && typeof res.json === 'function') {
        status = Number(res.status) || (res.ok ? 200 : 0);
        data = await res.json();
      }
      const good = status >= 200 && status < 300 && Boolean(data) && typeof data === 'object' && data.ok !== false;
      return { ok: good, status, data };
    } catch (e) {
      return { ok: false, status: Number(e && e.status) || 0, data: null };
    } finally {
      if (ctrl) st.aborters.delete(ctrl);
    }
  }

  /* 快照可位于顶层或 layout_prefs 之下；结构不符、终端不符或非当前主体时返回 null */
  function readSnapshot(surface, raw) {
    if (!raw || typeof raw !== 'object' || raw.ok === false) return null;
    const snap = raw.layout_prefs && typeof raw.layout_prefs === 'object' ? raw.layout_prefs : raw;
    if (snap.ok === false || !Array.isArray(snap.items)) return null;
    if (snap.surface !== undefined && snap.surface !== surface) return null;
    const subjectKey = window.ZyLayoutPrefs.subjectKey(surface);
    const given = typeof snap.prefs_subject === 'string' ? snap.prefs_subject.trim() : '';
    const subject = surface === 'portal' && /^u_[0-9a-f]{16}$/.test(given) ? 'user:' + given : given;
    if (!canPersist(surface, subjectKey) || subject !== subjectKey) return null;
    if (!isCount(snap.subject_gen, 1) || !isCount(snap.reset_epoch, 0)) return null;
    const items = new Map();
    snap.items.forEach(it => {
      if (!it || typeof it.page_id !== 'string' || typeof it.panel_id !== 'string' || ![-1, 0, 1].includes(it.pin_mode)) return;
      items.set(prefKey(surface, subjectKey, it.page_id, it.panel_id), { mode: it.pin_mode, rev: isCount(it.revision, 1) ? it.revision : 1 });
    });
    return { subjectKey, barrier: { gen: snap.subject_gen, epoch: snap.reset_epoch }, items };
  }
  /* 屏障未知的点击只能归入初代未重置态；一旦发生过重置或删档，便无从证明它晚于该事件，连同旧屏障的点击一并作废 */
  function settleDirty(st, barrier) {
    Array.from(st.dirty).forEach(([key, entry]) => {
      if (!entry.barrier && isPristine(barrier)) entry.barrier = barrier;
      else if (!sameBarrier(entry.barrier, barrier)) st.dirty.delete(key);
    });
  }
  /* 快照有效但屏障落后于本机 */
  function isStaleSnapshot(surface, raw) {
    const snap = readSnapshot(surface, raw);
    const known = snap && readBarrier(surface, snap.subjectKey);
    return Boolean(known) && compareBarrier(snap.barrier, known) < 0;
  }
  /*
   * 采纳云端快照并静默重绘。屏障落后于本机的快照视为迟到响应或对端尚未同步，一律丢弃；
   * 拉取、冲突与重置回执同此规则，本机屏障只进不退。
   */
  function adoptSnapshot(surface, raw) {
    const snap = readSnapshot(surface, raw);
    if (!snap) return false;
    const { subjectKey, barrier, items } = snap;
    const st = syncStateOf(surface);
    const known = readBarrier(surface, subjectKey);
    const order = known ? compareBarrier(barrier, known) : 1;
    if (order < 0) return false;
    const merge = order === 0;
    settleDirty(st, barrier);
    storeWrite(barrierKey(surface, subjectKey), JSON.stringify(barrier));

    const seedOpen = isPristine(barrier);
    const seeds = [];
    listRecords(surface, subjectKey).forEach(({ key, pageId, panelId, record }) => {
      if (items.has(key) || st.dirty.has(key)) return;
      if (record && record.legacy && seedOpen) {
        if (SYNC_ID.test(pageId) && SYNC_ID.test(panelId)) seeds.push({ key, pageId, panelId, mode: record.mode });
        return;
      }
      /* 同屏障内已获确认的记录不会从云端消失，缺失只说明这份快照较旧 */
      if (merge && record && !record.legacy && record.rev > 0 && sameBarrier(record, barrier)) return;
      storeRemove(key);
    });
    const revOf = key => {
      const local = readRecord(key);
      return local && !local.legacy && sameBarrier(local, barrier) ? local.rev : 0;
    };
    items.forEach((item, key) => {
      if (st.dirty.has(key) || (merge && revOf(key) > item.rev)) return;
      writeRecord(key, item.mode, barrier, item.rev);
    });
    st.dirty.forEach((entry, key) => {
      const item = items.get(key);
      writeRecord(key, entry.mode, barrier, Math.max(revOf(key), item ? item.rev : 0));
    });

    if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface, keepTemp: true });
    if (seeds.length) pushSeeds(surface, st, seeds.slice(0, PUSH_MAX_ITEMS));
    if (st.dirty.size && !st.timer && !st.writing) schedulePush(surface, st);
    return true;
  }
  const toItem = e => ({ page_id: e.pageId, panel_id: e.panelId, pin_mode: e.mode });

  /* V2.8.1 遗留偏好首台导入：成功后才转为带版本记录，失败则原样保留到下次快照 */
  async function pushSeeds(surface, st, seeds) {
    if (st.seeding || st.seedOff) return;
    st.seeding = true;
    const res = await syncRequest(surface, st, 'PUT', '', { expected_subject: st.subject, seed_only: true, items: seeds.map(toItem) });
    st.seeding = false;
    if (!isLive(surface, st)) return;
    if (!res.ok) {
      if (isRejected(res.status)) st.seedOff = true;
      return;
    }
    seeds.forEach(({ key }) => {
      const local = readRecord(key);
      if (local && local.legacy && !st.dirty.has(key)) writeRecord(key, local.mode, { gen: 1, epoch: 0 }, 1);
    });
    adoptSnapshot(surface, res.data);
  }
  function schedulePush(surface, st) {
    clearTimeout(st.timer);
    st.timer = setTimeout(() => pushDirty(surface, st), PUSH_DELAY_MS);
  }
  /* 同一时刻至多一个批次在途，保证同一面板连续点击按顺序到达 */
  async function pushDirty(surface, st) {
    clearTimeout(st.timer);
    st.timer = 0;
    if (!isLive(surface, st) || !st.dirty.size || st.resetting) return;
    if (st.writing) { st.again = true; return; }
    st.writing = true;
    st.again = false;
    let more = false;
    try { more = await pushBatch(surface, st); } finally { st.writing = false; }
    if (isLive(surface, st) && st.dirty.size && (more || st.again)) schedulePush(surface, st);
  }
  /* 返回 true 表示本批已了结，可继续发送剩余项 */
  async function pushBatch(surface, st) {
    let current = readBarrier(surface, st.subject);
    if (!current) {
      await window.ZyLayoutPrefs.pull(surface, { force: true });
      if (!isLive(surface, st) || st.resetting) return false;
      current = readBarrier(surface, st.subject);
      if (!current) return false;
    }
    /* 屏障可能由其他标签页先行取得，未绑定的点击在此按同一规则归入或作废 */
    const unbound = Array.from(st.dirty).filter(([, entry]) => !entry.barrier);
    if (unbound.length && isPristine(current)) {
      unbound.forEach(([, entry]) => { entry.barrier = current; });
    } else if (unbound.length) {
      unbound.forEach(([key]) => {
        const local = readRecord(key);
        st.dirty.delete(key);
        if (local && local.legacy) storeRemove(key);
      });
      window.syncZyPanelDeck({ surface, keepTemp: true });
    }
    const queue = Array.from(st.dirty);
    if (!queue.length) return false;
    const base = queue[0][1].barrier;
    const batch = queue.filter(([, entry]) => sameBarrier(entry.barrier, base)).slice(0, PUSH_MAX_ITEMS);
    const res = await syncRequest(surface, st, 'PUT', '', {
      expected_subject: st.subject,
      base_subject_gen: base.gen,
      base_reset_epoch: base.epoch,
      seed_only: false,
      items: batch.map(([, entry]) => toItem(entry)),
    });
    if (!isLive(surface, st)) return false;
    if (!res.ok && !isRejected(res.status)) return false;
    /* 冲突来自尚未同步到本机屏障的节点：点击仍有效，留待下次拉取成功后补推，不立即重发 */
    if (res.ok && res.data.conflict === true && isStaleSnapshot(surface, res.data)) return false;
    /* 等待期间又被点击过的面板已换成新条目，继续留在队列 */
    batch.forEach(([key, entry]) => {
      entry.settled = true;
      if (st.dirty.get(key) === entry) st.dirty.delete(key);
    });
    /* 其余冲突以服务端快照为准，本批不重发 */
    if (res.ok) adoptSnapshot(surface, res.data);
    return true;
  }
  /* 门户页面存在 id 为 toast 的元素，因此按终端取函数，不可互相兜底 */
  function notify(surface, text) {
    if (surface === 'portal' && typeof showToast === 'function') showToast(text);
    else if (surface === 'admin' && typeof toast === 'function') toast(text);
  }

  window.ZyLayoutPrefs = {
    subjectKey(surface) {
      if (surface === 'admin') return 'admin:global';
      try {
        /* 门户以顶层 const 声明 STATE，不会挂到 window；声明前访问会抛错，按未登录处理 */
        const user = (window.STATE || STATE).lastUser;
        /* 只认后端下发的不可逆主体标识 prefs_subject，绝不回退到其他账号字段 */
        const raw = user && user.prefs_subject;
        const uid = typeof raw === 'string' ? raw.trim() : '';
        if (/^u_[0-9a-f]{16}$/.test(uid)) return 'user:' + uid;
      } catch (e) {}
      return 'user:anon';
    },
    get(surface, subjectKey, pageId, panelId) {
      const key = prefKey(surface, subjectKey, pageId, panelId);
      if (!canPersist(surface, subjectKey)) return memory.has(key) ? memory.get(key) : -1;
      const record = readRecord(key);
      if (!record) return -1;
      const barrier = record.legacy ? null : readBarrier(surface, subjectKey);
      return barrier && !sameBarrier(record, barrier) ? -1 : record.mode;
    },
    set(surface, subjectKey, pageId, panelId, mode) {
      const key = prefKey(surface, subjectKey, pageId, panelId);
      const clean = cleanMode(mode);
      if (!canPersist(surface, subjectKey)) {
        memory.set(key, clean);
        return clean;
      }
      /* 屏障未知时沿用无屏障的纯值写法，待首次取得云端快照后再升级 */
      const barrier = readBarrier(surface, subjectKey);
      if (barrier) {
        const prev = readRecord(key);
        writeRecord(key, clean, barrier, prev && !prev.legacy && sameBarrier(prev, barrier) ? prev.rev : 0);
      } else if (clean === -1) {
        storeRemove(key);
      } else {
        storeWrite(key, String(clean));
      }
      if (subjectKey === this.subjectKey(surface) && SYNC_ID.test(pageId) && SYNC_ID.test(panelId)) {
        const st = syncStateOf(surface);
        st.dirty.set(key, { pageId, panelId, mode: clean, barrier });
        schedulePush(surface, st);
      }
      return clean;
    },
    /* 采纳 /me 等接口随附的快照；返回是否已采纳 */
    applySnapshot(surface, snap) {
      return SYNC_ENDPOINTS.has(surface) && adoptSnapshot(surface, snap);
    },
    /* 静默拉取：单飞去重并节流，opts.force 跳过节流；任何失败都只返回 false，不清空本地、不提示 */
    pull(surface, opts) {
      if (!canPersist(surface, this.subjectKey(surface))) return Promise.resolve(false);
      const st = syncStateOf(surface);
      if (st.pulling) return st.pulling;
      const now = Date.now();
      if (!(opts && opts.force) && st.pulledAt && Math.abs(now - st.pulledAt) < PULL_GAP_MS) return Promise.resolve(false);
      st.pulledAt = now;
      st.pulling = syncRequest(surface, st, 'GET', '').then(res => {
        st.pulling = null;
        return isLive(surface, st) && res.ok ? adoptSnapshot(surface, res.data) : false;
      });
      return st.pulling;
    },
    /* 恢复当前终端全部页面的默认布局；成功返回 true，失败返回 false，会话已切换返回 null */
    reset(surface) {
      if (!canPersist(surface, this.subjectKey(surface))) return Promise.resolve(false);
      const st = syncStateOf(surface);
      if (st.resetting) return st.resetting;
      /* 重置前的点击只在发出请求前清空；等待期间的新点击由 adoptSnapshot 按屏障决定去留 */
      const before = Array.from(st.dirty);
      clearTimeout(st.timer);
      st.timer = 0;
      st.dirty.clear();
      const resume = () => { if (st.dirty.size && !st.timer) schedulePush(surface, st); };
      const run = async () => {
        const res = await syncRequest(surface, st, 'POST', '/reset', { expected_subject: st.subject });
        if (!isLive(surface, st)) return null;
        st.resetting = null;
        if (!res.ok) {
          /* 重置未生效：仍属当前屏障且未被新点击取代的旧点击放回队列 */
          const known = readBarrier(surface, st.subject);
          before.forEach(([key, entry]) => {
            const current = known ? sameBarrier(entry.barrier, known) : !entry.barrier;
            if (current && !entry.settled && !st.dirty.has(key)) st.dirty.set(key, entry);
          });
          resume();
          return false;
        }
        /* 迟到的旧回执整体忽略：本机屏障、缓存与新点击均已更新，不得回退 */
        if (isStaleSnapshot(surface, res.data)) {
          resume();
          return false;
        }
        if (!adoptSnapshot(surface, res.data)) {
          const pulled = await this.pull(surface, { force: true });
          if (!isLive(surface, st)) return null;
          resume();
          if (!pulled) return false;
        }
        resume();
        window.syncZyPanelDeck({ surface, closeMenus: true, clearTemp: true });
        notify(surface, '已恢复默认面板布局');
        return true;
      };
      st.resetting = run();
      return st.resetting;
    },
    /* 退出、失效或封禁时调用：取消防抖、中止在途请求、清空待推队列，迟到响应一律作废 */
    abortPending(surface) {
      abortSync(surface);
    },
    /* fn(url, init) 与 fetch 同参；传入非函数则恢复默认 fetch */
    setTransport(surface, fn) {
      if (typeof fn === 'function') transports.set(surface, fn);
      else transports.delete(surface);
    },
  };
  /* 离开页面前立即送出仍在防抖中的点击 */
  window.addEventListener('pagehide', () => {
    syncStates.forEach((st, surface) => { if (st.timer) pushDirty(surface, st); });
  });

  /* ---------- 图标与控件 ---------- */
  const glyph = (inner, extra) => '<span class="zy-act-glyph" aria-hidden="true"><svg viewBox="0 0 24 24">' + inner + '</svg>' + (extra || '') + '</span>';
  const PIN_PATHS = '<g transform="rotate(45 12 12)"><path d="M12 17v5"/><path class="zy-act-fill" d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></g>';
  const TEMP_PATHS = '<path class="zy-act-out" d="M13.5 10.5 20 4M14.5 4H20v5.5M10.5 13.5 4 20M9.5 20H4v-5.5"/>'
    + '<path class="zy-act-in" d="M20.5 3.5 14 10M14 4.5V10h5.5M3.5 20.5 10 14M10 19.5V14H4.5"/>';
  const ACTS_HTML = '<div class="zy-panel-acts">'
    + '<button type="button" class="zy-act-btn zy-act-hub" data-tip="展开方式" aria-label="展开方式" aria-expanded="false">' + glyph(PIN_PATHS, '<i class="zy-act-dot"></i>') + '</button>'
    + '<button type="button" class="zy-act-btn zy-act-pin" data-tip="固定展开" aria-label="固定展开">' + glyph(PIN_PATHS) + '</button>'
    + '<button type="button" class="zy-act-btn zy-act-temp" data-tip="临时展开" aria-label="临时展开">' + glyph(TEMP_PATHS) + '</button>'
    + '</div>';

  /* ---------- 状态与渲染 ---------- */
  const temporaryPanelIds = new Map();   /* (surface, subjectKey, pageId) -> 该主体该页唯一的 temporaryPanelId */
  let openActs = null;                   /* 当前展开的收纳抽屉，全页至多一个 */
  const headOf = panel => panel.querySelector(':scope > .zy-panel-head');
  const actsOf = panel => panel.querySelector(':scope > .zy-panel-head > .zy-panel-acts');
  function pageKeyOf(deck) {
    const surface = deck.dataset.surface || '';
    return joinKey([surface, window.ZyLayoutPrefs.subjectKey(surface), deck.dataset.pageId || '']);
  }
  function clearTempForDeck(deck) {
    const surface = encPart(deck.dataset.surface || '');
    const pageId = encPart(deck.dataset.pageId || '');
    for (const k of Array.from(temporaryPanelIds.keys())) {
      if (k.startsWith(surface + '|') && k.endsWith('|' + pageId)) temporaryPanelIds.delete(k);
    }
    /* 匿名偏好不落盘，随退出或会话重置一并清除，避免带给下一位访客 */
    const anonPrefix = joinKey([PREF_PREFIX, deck.dataset.surface || '', 'user:anon', deck.dataset.pageId || '']) + '|';
    for (const k of Array.from(memory.keys())) {
      if (k.startsWith(anonPrefix)) memory.delete(k);
    }
  }
  function prefArgs(panel, deck) {
    const surface = deck.dataset.surface || '';
    return [surface, window.ZyLayoutPrefs.subjectKey(surface), deck.dataset.pageId || '', panel.dataset.panelId || ''];
  }
  function isPinned(panel, deck) {
    const mode = window.ZyLayoutPrefs.get(...prefArgs(panel, deck));
    return mode === 1 || (mode === -1 && panel.dataset.defaultPin === '1');
  }
  function setTip(btn, text) {
    btn.dataset.tip = text;
    btn.setAttribute('aria-label', text);
  }
  /* 隐藏编码只在首次见到面板时绑定一次序号，之后重绘一律沿用，绝不按视觉坐标重编号 */
  /* 合法序号仅限 1..max（max 为本舞台面板数），越界一律视为无效并走兜底补位 */
  const seqFrom = (text, max) => {
    const n = /^[0-9]+$/.test(text || '') ? Number(text) : 0;
    return n >= 1 && n <= max ? n : 0;
  };
  function bindPanelSeqs(deck, panels) {
    const prefix = (deck.dataset.surface || '') + '.' + (deck.dataset.pageId || '') + '.';
    const max = panels.length;
    const used = new Set();
    const seqs = new Map();
    const claim = (panel, seq) => {
      if (!seq || used.has(seq)) return;
      used.add(seq);
      seqs.set(panel, seq);
    };
    panels.forEach(panel => claim(panel, seqFrom(panel.dataset.panelSeq, max)));
    panels.forEach(panel => {
      const code = panel.dataset.panelCode || '';
      if (!seqs.has(panel) && code.startsWith(prefix)) claim(panel, seqFrom(code.slice(prefix.length), max));
    });
    /* 缺失、非法、越界、前缀不符或重复的编码：按初始 DOM 顺序补最小空位 */
    let next = 1;
    panels.forEach(panel => {
      if (!seqs.has(panel)) {
        while (used.has(next)) next += 1;
        claim(panel, next);
      }
      const seq = String(seqs.get(panel));
      const code = prefix + seq.padStart(2, '0');
      if (panel.dataset.panelSeq !== seq) panel.dataset.panelSeq = seq;
      if (panel.dataset.panelCode !== code) panel.dataset.panelCode = code;
    });
    return seqs;
  }
  function renderDeck(deck, keepTemp) {
    const pageKey = pageKeyOf(deck);
    let tempId = temporaryPanelIds.get(pageKey);
    const panels = Array.from(deck.querySelectorAll(':scope > .zy-panel'));
    const seqs = bindPanelSeqs(deck, panels);
    const maxSeq = Math.max(0, ...seqs.values());
    panels.forEach(panel => {
      const pinned = isPinned(panel, deck);
      if (!keepTemp && pinned && tempId !== undefined && tempId === panel.dataset.panelId) {
        temporaryPanelIds.delete(pageKey);
        tempId = undefined;
      }
      const temp = !pinned && tempId !== undefined && tempId === panel.dataset.panelId;
      panel.classList.toggle('is-pinned', pinned);
      panel.classList.toggle('is-temp-open', temp);
      /* 双区排序：未展开区按序号在上，展开区整体下沉且同样按序号升序 */
      const seq = seqs.get(panel);
      panel.style.setProperty('--zy-order', String(pinned || temp ? maxSeq + seq : seq));
      const acts = actsOf(panel);
      if (!acts) return;
      setTip(acts.querySelector('.zy-act-pin'), pinned ? '取消固定' : '固定展开');
      const tempBtn = acts.querySelector('.zy-act-temp');
      setTip(tempBtn, temp ? '收起面板' : '临时展开');
      tempBtn.disabled = pinned;
    });
  }
  function closeDrawer() {
    if (!openActs) return;
    const acts = openActs;
    const hub = acts.querySelector('.zy-act-hub');
    const hadFocus = acts.contains(document.activeElement);
    openActs = null;
    acts.classList.remove('is-act-open');
    hub.setAttribute('aria-expanded', 'false');
    hideTip();
    if (hadFocus) hub.focus({ preventScroll: true });
  }
  function openDrawer(acts) {
    closeDrawer();
    openActs = acts;
    acts.classList.add('is-act-open');
    acts.querySelector('.zy-act-hub').setAttribute('aria-expanded', 'true');
    hideTip();
    acts.querySelector('.zy-act-pin').focus({ preventScroll: true });
  }
  /* 布局切换前后，让被操作面板的标题停在视口同一高度；仅限手动点击，初始化与偏好同步不得调用 */
  function keepHeadInPlace(panel, change) {
    const head = headOf(panel);
    const before = head.getBoundingClientRect().top;
    change();
    const diff = head.getBoundingClientRect().top - before;
    if (Math.abs(diff) >= 1) window.scrollBy({ top: diff, left: 0, behavior: 'instant' });
    /* 滚动到页面尽头仍补偿不足时，至少保证标题完整可见 */
    const rect = head.getBoundingClientRect();
    if (rect.top < 0 || rect.bottom > window.innerHeight) head.scrollIntoView({ block: 'nearest', behavior: 'instant' });
  }
  function runAct(btn) {
    const acts = btn.closest('.zy-panel-acts');
    if (btn.matches('.zy-act-hub')) { openDrawer(acts); return; }
    const panel = btn.closest('.zy-panel');
    const deck = panel.closest('.zy-deck');
    const pageKey = pageKeyOf(deck);
    keepHeadInPlace(panel, () => {
      if (btn.matches('.zy-act-pin')) {
        const pinned = isPinned(panel, deck);
        window.ZyLayoutPrefs.set(...prefArgs(panel, deck), pinned ? 0 : 1);
        if (temporaryPanelIds.get(pageKey) === panel.dataset.panelId) temporaryPanelIds.delete(pageKey);
      } else if (temporaryPanelIds.get(pageKey) === panel.dataset.panelId) {
        temporaryPanelIds.delete(pageKey);
      } else {
        temporaryPanelIds.set(pageKey, panel.dataset.panelId);
      }
      closeDrawer();
      renderDeck(deck);
    });
  }

  /*
   * 按当前主体的偏好重绘面板。opts 均可省略：
   *   closeMenus / clearTemp   收起收纳抽屉 / 释放临时展开名额并清除匿名偏好
   *   surface / pageId         只处理匹配的面板舞台，缺省处理全部
   *   keepTemp                 云端静默重绘专用：即使面板已固定，也不释放其临时展开名额
   */
  window.syncZyPanelDeck = function(opts) {
    const o = opts || {};
    document.querySelectorAll('.zy-deck').forEach(deck => {
      if (o.surface && deck.dataset.surface !== o.surface) return;
      if (o.pageId && deck.dataset.pageId !== o.pageId) return;
      if (o.closeMenus && openActs && deck.contains(openActs)) closeDrawer();
      if (o.clearTemp) clearTempForDeck(deck);
      renderDeck(deck, Boolean(o.keepTemp));
    });
  };
  /* 可重复调用：只为尚无控件的面板头补上收纳激活器 */
  window.initZyPanelDeck = function() {
    document.querySelectorAll('.zy-deck > .zy-panel > .zy-panel-head').forEach(head => {
      if (!head.querySelector(':scope > .zy-panel-acts')) head.insertAdjacentHTML('beforeend', ACTS_HTML);
    });
    window.syncZyPanelDeck();
  };

  /* ---------- 悬浮提示：复用 #zyTipBox，.tip 仍由主题脚本负责 ---------- */
  const TIP_TARGET = '.zy-act-btn[data-tip], .zy-tip[data-tip]:not(.tip)';
  const tipFrom = e => (e.target && e.target.closest ? e.target.closest(TIP_TARGET) : null);
  let activeTip = null;
  function showTip(el) {
    const box = document.getElementById('zyTipBox');
    const text = el.dataset.tip;
    if (!box || !text) return;
    activeTip = el;
    box.textContent = text;
    box.style.left = '0px';
    box.style.top = '0px';
    box.classList.add('show');
    const r = el.getBoundingClientRect();
    const pad = 10, w = box.offsetWidth, h = box.offsetHeight;
    const top = r.top < h + 20 ? r.bottom + 8 : r.top - h - 8;
    const left = r.left + r.width / 2 - w / 2;
    box.style.left = Math.round(Math.max(pad, Math.min(left, window.innerWidth - w - pad))) + 'px';
    box.style.top = Math.round(Math.max(pad, Math.min(top, window.innerHeight - h - pad))) + 'px';
  }
  function hideTip() {
    if (!activeTip) return;
    activeTip = null;
    const box = document.getElementById('zyTipBox');
    if (!box) return;
    box.classList.remove('show');
    box.style.left = '-9999px';
    box.style.top = '-9999px';
  }
  document.addEventListener('mouseover', e => {
    const el = tipFrom(e);
    if (el && el !== activeTip) showTip(el);
  });
  document.addEventListener('mouseout', e => {
    if (activeTip && !activeTip.contains(e.relatedTarget)) hideTip();
  });
  document.addEventListener('focusin', e => {
    const el = tipFrom(e);
    if (el && el.matches(':focus-visible')) showTip(el);
  });
  document.addEventListener('focusout', hideTip);
  window.addEventListener('scroll', hideTip, true);

  /* ---------- 委托交互 ---------- */
  document.addEventListener('click', e => {
    const btn = e.target && e.target.closest ? e.target.closest('.zy-panel-acts > .zy-act-btn') : null;
    if (btn && !btn.disabled) runAct(btn);
  });
  document.addEventListener('click', async e => {
    const btn = e.target && e.target.closest ? e.target.closest('[data-zy-layout-reset]') : null;
    const surface = btn ? btn.getAttribute('data-zy-layout-reset') : '';
    if (!SYNC_ENDPOINTS.has(surface)) return;
    if (surface === 'admin' && !confirm("确认恢复管理后台全部页面的默认面板布局？该操作将同步至所有管理员设备（明暗主题与强调色不受影响）。")) return;
    if (await window.ZyLayoutPrefs.reset(surface) === false) notify(surface, '恢复失败，请稍后重试');
  });
  const dismissOutside = e => { if (openActs && !e.composedPath().includes(openActs)) closeDrawer(); };
  document.addEventListener('pointerdown', dismissOutside, true);
  document.addEventListener('click', dismissOutside, true);
  /* 早于树菜单注册的捕获监听：弹窗优先，其次收起抽屉并截断事件，最后才轮到树菜单 */
  window.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !openActs) return;
    if (document.querySelector('.modal-bg.open, .p-modal-bg.open')) return;
    const visible = openActs.getClientRects().length > 0;
    closeDrawer();
    if (visible) e.stopImmediatePropagation();
  }, true);

  window.initZyPanelDeck();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => window.initZyPanelDeck());
})();
"""

LOGIN_ZY_HTML = (
    r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="default" />
<meta name="theme-color" content="#eef7f4" />
<title>登录控制台 · 雲猫小锅饭</title>
__FAVICON_LINK_HTML__
__THEME_BOOT_SCRIPT__
<style>
__THEME_SHARED_CSS__
  body {
    min-height: 100vh; min-height: 100dvh; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    padding: max(20px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right)) max(20px, env(safe-area-inset-bottom)) max(16px, env(safe-area-inset-left));
  }
  .login-card { width: 100%; max-width: 404px; padding: 32px 28px 22px; border-radius: 26px; }
  .login-top { display: flex; flex-direction: column; align-items: center; gap: 8px; margin-bottom: 20px; }
  .guard-pad {
    width: 72px; height: 72px; border-radius: 20px;
    background: linear-gradient(150deg, var(--primary-soft), var(--surface-high));
    border: 1px solid var(--primary-border);
    display: inline-flex; align-items: center; justify-content: center; overflow: hidden;
  }
  h1 { font-size: 1.28rem; font-weight: 700; margin: 2px 0 0; letter-spacing: -0.01em; }
  .sub { font-size: 0.83rem; color: var(--muted); text-align: center; margin: 0; line-height: 1.5; }
  .step { display: flex; flex-direction: column; gap: 12px; animation: stepIn .24s var(--ease-press); }
  .step.hidden { display: none; }
  @keyframes stepIn { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
  .alert {
    font-size: 0.82rem; line-height: 1.5; padding: 9px 12px; border-radius: 12px;
    background: var(--err-soft); color: var(--err); border: 1px solid var(--err-soft);
  }
  .lock-note {
    display: flex; align-items: flex-start; gap: 9px; margin-bottom: 14px;
    font-size: 0.82rem; line-height: 1.5; padding: 10px 12px; border-radius: 12px;
    background: var(--primary-soft); color: var(--primary-ink); border: 1px solid var(--primary-border);
  }
  .lock-note svg {
    width: 16px; height: 16px; flex-shrink: 0; margin-top: 2px;
    stroke: currentColor; fill: none; stroke-width: 1.85; stroke-linecap: round; stroke-linejoin: round;
  }
  .btn-wide { width: 100%; min-height: 46px; font-size: 0.92rem; border-radius: 14px; }
  .btn-wide svg { width: 18px; height: 18px; }
  .btn-passkey { box-shadow: 0 6px 18px -6px var(--primary-border); }
  .divider { display: flex; align-items: center; gap: 10px; font-size: 0.74rem; color: var(--muted); }
  .divider::before, .divider::after { content: ""; flex: 1; height: 1px; background: var(--border); }
  .field { position: relative; }
  .field input { height: 46px; padding: 0 46px 0 14px; font-size: 0.92rem; border-radius: 14px; }
  .toggle {
    position: absolute; right: 8px; top: 50%; transform: translateY(-50%);
    border: none; background: transparent; cursor: pointer; color: var(--muted);
    width: 34px; height: 34px; display: inline-flex; align-items: center; justify-content: center; border-radius: 10px;
  }
  .toggle:hover { color: var(--text); background: var(--surface-high); }
  .toggle svg { width: 17px; height: 17px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  .trust {
    display: flex; align-items: flex-start; gap: 9px; font-size: 0.79rem; color: var(--muted);
    line-height: 1.45; cursor: pointer; user-select: none; padding: 2px 2px;
  }
  .trust input { width: 17px; height: 17px; margin: 1px 0 0; padding: 0; flex-shrink: 0; accent-color: var(--primary); cursor: pointer; }
  .totp-input {
    height: 58px; text-align: center; font-size: 1.7rem; font-weight: 700; letter-spacing: 0.42em;
    padding: 0 0 0 0.42em; border-radius: 16px; font-variant-numeric: tabular-nums;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  .link-btn {
    appearance: none; border: 0; background: transparent; color: var(--muted); cursor: pointer;
    font-size: 0.8rem; font-weight: 600; padding: 8px; border-radius: 10px; align-self: center; min-height: 40px;
  }
  .link-btn:hover { color: var(--text); background: var(--surface-high); }
  .msg { font-size: 0.82rem; text-align: center; min-height: 18px; }
  .msg.err { color: var(--err); }
  .msg.ok { color: var(--ok); }
  .note { font-size: 0.75rem; color: var(--muted); text-align: center; line-height: 1.5; }
  .login-corner {
    position: fixed; z-index: 5;
    top: calc(12px + env(safe-area-inset-top)); right: calc(12px + env(safe-area-inset-right));
  }
  .login-card input:not([type="checkbox"]) { background: var(--liquid-input-bg); }
  .login-foot {
    margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }
  @media (max-width: 768px) {
    input, select, textarea { font-size: 16px !important; }
    .totp-input { font-size: 1.6rem !important; }
    .btn, button.submit, .link-btn { min-height: 44px; }
    .login-card { padding: 26px 18px 18px; border-radius: 22px; }
    body { padding-top: max(56px, calc(46px + env(safe-area-inset-top))); }
  }
</style>
</head>
<body>
<div class="login-corner">__ACCENT_PICKER_HTML__</div>
<div class="login-card glass-surface liquid-card">
  <div class="login-top">
    <div class="guard-pad">__GUARD_CAT_SVG__</div>
    <h1>雲猫小锅饭</h1>
    <p class="sub" id="subTitle">黑猫看锅中 · 验证管理员身份进入后台</p>
  </div>

  <div class="lock-note hidden" id="lockedNotice" role="status">
    <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>
    <span>管理会话已闲置超时或已锁定，请重新验证进入</span>
  </div>
  <div class="alert hidden" id="errBox" role="alert"></div>

  <!-- Step 1: primary login -->
  <div class="step" id="step1">
    <button class="btn btn-primary btn-wide btn-passkey hidden" type="button" id="pkBtn" data-login-action="passkey">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 11v3a8 8 0 0 1-1 4"/><path d="M8.5 7.5A5 5 0 0 1 17 11v1.5a12 12 0 0 1-.6 3.8"/><path d="M6 10a6.5 6.5 0 0 1 .7-2.9"/><path d="M6 13.5a14 14 0 0 1-.4 3.5"/><path d="M14 13.5c0 2.3-.4 4.4-1.2 6.3"/><path d="M4.5 4.9A9.5 9.5 0 0 1 21.5 11v1"/></svg>
      Passkey 指纹 / 硬件密钥验证
    </button>
    <button class="link-btn hidden" type="button" data-pk-scope="admin_host">改用旧管理域密钥验证</button>
    <div class="note hidden" id="pkNote">尚未绑定 Passkey，可在后台「安全审计」中为本设备添加通行密钥。</div>
    <div class="divider hidden" id="pkDivider">或使用管理员密码</div>

    <form id="f" style="display:flex;flex-direction:column;gap:12px;">
      <div class="field">
        <input id="pw" type="password" placeholder="管理员密码" autocomplete="current-password" autofocus />
        <button class="toggle" type="button" id="tg" title="显示或隐藏密码" aria-label="显示或隐藏密码">
          <svg viewBox="0 0 24 24"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
        </button>
      </div>
      <button class="btn btn-primary btn-wide submit" type="submit" id="sb">进入控制台</button>
    </form>

    <div class="divider hidden" id="dcDivider">或</div>
    <button class="btn btn-ghost btn-wide hidden" type="button" id="dcBtn" data-login-action="discord">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 7.6a13 13 0 0 1 7 0M8.5 16.6c2.3.7 4.7.7 7 0"/><path d="M7.4 7.8 5 8.6C3.5 11.3 2.8 14 3 17c1.4 1.1 2.9 1.8 4.5 2.2l1-1.8M16.6 7.8l2.4.8c1.5 2.7 2.2 5.4 2 8.4-1.4 1.1-2.9 1.8-4.5 2.2l-1-1.8"/><circle cx="9.5" cy="13" r="1"/><circle cx="14.5" cy="13" r="1"/></svg>
      使用本人 Discord 验证
    </button>

    <label class="trust"><input type="checkbox" id="trust1" checked data-trust-sync /><span>信任此设备 30 天（免重复二步验证，高危操作仍需验码）</span></label>
  </div>

  <!-- Step 2: second factor -->
  <div class="step hidden" id="step2">
    <form id="totpForm" class="hidden" style="display:flex;flex-direction:column;gap:12px;">
      <div class="note" style="font-size:0.8rem;">打开身份验证器 App，输入 6 位动态验证码</div>
      <input id="totp" class="totp-input" type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="one-time-code" maxlength="6" placeholder="000000" aria-label="6 位动态验证码" />
      <button class="btn btn-primary btn-wide" type="submit" id="totpBtn">验证并进入</button>
    </form>
    <button class="btn btn-ghost btn-wide hidden" type="button" id="pk2Btn" data-login-action="passkey">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 11v3a8 8 0 0 1-1 4"/><path d="M8.5 7.5A5 5 0 0 1 17 11v1.5a12 12 0 0 1-.6 3.8"/><path d="M6 10a6.5 6.5 0 0 1 .7-2.9"/><path d="M6 13.5a14 14 0 0 1-.4 3.5"/><path d="M14 13.5c0 2.3-.4 4.4-1.2 6.3"/><path d="M4.5 4.9A9.5 9.5 0 0 1 21.5 11v1"/></svg>
      改用 Passkey 指纹 / 硬件密钥验证
    </button>
    <button class="link-btn hidden" type="button" data-pk-scope="admin_host">改用旧管理域密钥验证</button>
    <label class="trust"><input type="checkbox" id="trust2" checked data-trust-sync /><span>信任此设备 30 天（免重复二步验证，高危操作仍需验码）</span></label>
    <button class="link-btn" type="button" data-login-action="back">← 返回重新登录</button>
  </div>

  <div class="msg" id="msg"></div>

  <div class="login-foot">
    <a href="/portal" class="muted" style="text-decoration:none;font-size:0.78rem;">返回小锅饭门户</a>
    __THEME_SWITCHER_HTML__
  </div>
</div>
<script>
__THEME_WIDGET_JS__
var OPTS = { has_passkey: false, has_legacy_fallback: false, has_totp: false, has_discord_admin: false, two_fa_enabled: false, discord_login_url: '/auth/discord/admin-login' };
var f = document.getElementById('f'), pw = document.getElementById('pw'),
    sb = document.getElementById('sb'), msg = document.getElementById('msg'),
    tg = document.getElementById('tg');
var pm = location.pathname.match(/^\/portal-([A-Za-z0-9_-]+)/);
var PORTAL = pm ? pm[1] : '';

function $(id) { return document.getElementById(id); }
function show(id, on) { var el = $(id); if (el) el.classList.toggle('hidden', !on); }
function setMsg(text, cls) { msg.textContent = text || ''; msg.className = 'msg' + (cls ? ' ' + cls : ''); }
function showError(text) { var b = $('errBox'); b.textContent = text || ''; b.classList.toggle('hidden', !text); }
function trustOn() { return Boolean($('trust1').checked); }
function syncTrust(v) { $('trust1').checked = v; $('trust2').checked = v; }
function goAdmin() { setMsg('验证通过，正在跳转...', 'ok'); location.replace('/admin'); }

async function postJson(url, body) {
  var r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify(body || {}) });
  var j = await r.json().catch(function () { return {}; });
  return { ok: r.ok, status: r.status, data: j || {} };
}
function errText(res, fallback) {
  var d = res && res.data || {};
  return d.message || d.detail || (d.error && (d.error.message || d.error)) || fallback;
}

tg.onclick = function () { pw.type = pw.type === 'password' ? 'text' : 'password'; };

/* ---------- Step switching ---------- */
var METHODS = [];
function enterStep2(methods) {
  METHODS = (methods && methods.length) ? methods : [];
  if (!METHODS.length) {
    if (OPTS.has_totp) METHODS.push('totp');
    if (OPTS.has_passkey) METHODS.push('passkey');
    if (!METHODS.length) METHODS.push('totp');
  }
  var hasTotp = METHODS.indexOf('totp') >= 0;
  var hasPk = METHODS.indexOf('passkey') >= 0 && Boolean(window.PublicKeyCredential);
  show('step1', false); show('step2', true);
  show('totpForm', hasTotp); show('pk2Btn', hasPk);
  $('subTitle').textContent = '第二步 · 完成二步验证以进入后台';
  setMsg('');
  if (hasTotp) setTimeout(function () { $('totp').focus(); }, 60);
}
function backToStep1() {
  show('step2', false); show('step1', true);
  $('subTitle').textContent = '黑猫看锅中 · 验证管理员身份进入后台';
  $('totp').value = '';
  setMsg(''); showError('');
  sb.disabled = false; sb.textContent = '进入控制台';
  setTimeout(function () { pw.focus(); }, 60);
}

/* ---------- Password ---------- */
f.onsubmit = async function (e) {
  e.preventDefault();
  setMsg(''); showError('');
  if (!pw.value) { setMsg('请输入密码', 'err'); return; }
  sb.disabled = true; sb.textContent = '验证中...';
  try {
    var res = await postJson('/__gateway/login', { password: pw.value, portal: PORTAL, trust_device: trustOn() });
    var j = res.data;
    if (res.ok && j.success) {
      if (j.requires_2fa) { pw.value = ''; enterStep2(j.methods || []); return; }
      goAdmin(); return;
    }
    setMsg(errText(res, '密码错误'), 'err');
  } catch (err) {
    setMsg('网络错误，请重试', 'err');
  }
  sb.disabled = false; sb.textContent = '进入控制台';
};

/* ---------- Discord admin channel ---------- */
function discordAdminLogin() {
  var base = OPTS.discord_login_url || '/auth/discord/admin-login';
  location.href = base + (base.indexOf('?') >= 0 ? '&' : '?') + 'trust_device=' + (trustOn() ? '1' : '0');
}

/* ---------- TOTP ---------- */
var totpBusy = false;
$('totp').addEventListener('input', function () {
  var v = this.value.replace(/[^0-9]/g, '').slice(0, 6);
  if (v !== this.value) this.value = v;
  if (v.length === 6) submitTotp();
});
$('totpForm').onsubmit = function (e) { e.preventDefault(); submitTotp(); };
async function submitTotp() {
  var code = $('totp').value.replace(/[^0-9]/g, '');
  if (code.length !== 6) { setMsg('请输入 6 位验证码', 'err'); return; }
  if (totpBusy) return;
  totpBusy = true;
  var btn = $('totpBtn'); btn.disabled = true; btn.textContent = '验证中...';
  setMsg('');
  try {
    var res = await postJson('/__zy/admin/auth/2fa/totp', { code: code, trust_device: trustOn() });
    if (res.ok && res.data.success !== false) { goAdmin(); return; }
    setMsg(errText(res, '验证码错误或已过期'), 'err');
    $('totp').value = ''; $('totp').focus();
  } catch (err) {
    setMsg('网络错误，请重试', 'err');
  }
  totpBusy = false; btn.disabled = false; btn.textContent = '验证并进入';
}

/* ---------- Passkey (WebAuthn) ---------- */
function b64uToBuf(str) {
  var s = String(str || '').replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  var bin = atob(s), u = new Uint8Array(bin.length);
  for (var i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}
function bufToB64u(buf) {
  if (!buf) return null;
  var u = new Uint8Array(buf), s = '';
  for (var i = 0; i < u.length; i++) s += String.fromCharCode(u[i]);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
var pkBusy = false;
function setPkBusy(on) {
  pkBusy = on;
  document.querySelectorAll('[data-login-action="passkey"], [data-pk-scope]').forEach(function (b) { b.disabled = on; });
}
/* 同时持有父域与旧管理域密钥时，才提供旧管理域密钥入口 */
function syncLegacyFallback() {
  var hasFallback = OPTS.has_legacy_fallback === true || (OPTS.has_parent_passkey === true && OPTS.has_legacy_passkey === true);
  var on = hasFallback && Boolean(window.PublicKeyCredential);
  document.querySelectorAll('[data-pk-scope="admin_host"]').forEach(function (b) { b.classList.toggle('hidden', !on); });
}
async function passkeyLogin(rpScope) {
  if (pkBusy) return;
  if (!window.PublicKeyCredential || !navigator.credentials) { setMsg('当前浏览器不支持 Passkey，请改用其他方式', 'err'); return; }
  setMsg(''); showError('');
  setPkBusy(true);
  try {
    var optBody = { portal: PORTAL };
    if (rpScope) optBody.rp_scope = rpScope;
    var optRes = await postJson('/__zy/admin/auth/passkey/login/options', optBody);
    if (!optRes.ok) throw new Error(errText(optRes, 'Passkey 暂不可用'));
    var o = optRes.data || {};
    if (o.has_legacy_fallback === true) { OPTS.has_legacy_fallback = true; syncLegacyFallback(); }
    var pk = o.publicKey || (o.options && (o.options.publicKey || o.options)) || o;
    var publicKey = Object.assign({}, pk, { challenge: b64uToBuf(pk.challenge) });
    if (Array.isArray(pk.allowCredentials)) {
      publicKey.allowCredentials = pk.allowCredentials.map(function (c) { return Object.assign({}, c, { id: b64uToBuf(c.id) }); });
    }
    var cred = await navigator.credentials.get({ publicKey: publicKey });
    if (!cred) throw new Error('未获取到 Passkey 凭据');
    var credential = {
      id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
      response: {
        authenticatorData: bufToB64u(cred.response.authenticatorData),
        clientDataJSON: bufToB64u(cred.response.clientDataJSON),
        signature: bufToB64u(cred.response.signature),
        userHandle: bufToB64u(cred.response.userHandle)
      }
    };
    var verifyBody = { credential: credential, trust_device: trustOn(), portal: PORTAL };
    if (o.challenge_ticket) verifyBody.challenge_ticket = o.challenge_ticket;
    var res = await postJson('/__zy/admin/auth/passkey/login/verify', verifyBody);
    if (res.ok && res.data.success) { goAdmin(); return; }
    setMsg(errText(res, 'Passkey 验证失败'), 'err');
  } catch (err) {
    var name = err && err.name;
    setMsg(name === 'NotAllowedError' ? '已取消 Passkey 验证或操作超时' : ((err && err.message) || 'Passkey 验证失败'), 'err');
  }
  setPkBusy(false);
}

/* ---------- Delegated controls ---------- */
document.addEventListener('click', function (e) {
  var el = e.target && e.target.closest ? e.target.closest('[data-pk-scope], [data-login-action]') : null;
  if (!el) return;
  var scope = el.getAttribute('data-pk-scope');
  if (scope) { passkeyLogin(scope); return; }
  var action = el.getAttribute('data-login-action');
  if (action === 'passkey') passkeyLogin();
  else if (action === 'discord') discordAdminLogin();
  else if (action === 'back') backToStep1();
});
document.addEventListener('change', function (e) {
  if (e.target && e.target.matches && e.target.matches('[data-trust-sync]')) syncTrust(e.target.checked);
});

/* ---------- Startup ---------- */
var ERR_MAP = {
  oauth_cancelled: '已取消 Discord 授权，请重试或改用其他方式。',
  not_admin: '该 Discord 账号不是本站管理员。',
  invalid_oauth_state: '登录状态已失效，请重新发起验证。',
  pre2fa_expired: '二步验证已超时，请重新登录。',
  rate_limited: '尝试过于频繁，请稍后再试。',
  cluster_sync_unavailable: '集群主站暂不可达，认证服务已进入只读保护状态，请稍后重试。'
};
function applyOptions() {
  var pkOk = OPTS.has_passkey && Boolean(window.PublicKeyCredential);
  show('pkBtn', pkOk); show('pkDivider', pkOk);
  show('pkNote', !OPTS.has_passkey && OPTS.two_fa_enabled);
  show('dcBtn', OPTS.has_discord_admin); show('dcDivider', OPTS.has_discord_admin);
  syncLegacyFallback();
}
(async function init() {
  var params = new URLSearchParams(location.search);
  var errParam = params.get('error');
  var pre2fa = params.get('pre_2fa') === '1';
  var locked = params.get('locked') === '1';
  if (errParam || pre2fa || params.has('locked')) {
    try { history.replaceState({}, '', location.pathname + location.hash); } catch (e) {}
  }
  show('lockedNotice', locked);
  if (errParam) showError(ERR_MAP[errParam] || errParam);
  try {
    var r = await fetch('/__zy/admin/auth/public-options', { cache: 'no-store', credentials: 'same-origin' });
    if (r.ok) {
      var j = await r.json().catch(function () { return null; });
      if (j && typeof j === 'object') OPTS = Object.assign(OPTS, j);
    }
  } catch (e) {}
  applyOptions();
  if (pre2fa) enterStep2([]);
})();
</script>
</body>
</html>"""
    .replace("__FAVICON_LINK_HTML__", FAVICON_LINK_HTML)
    .replace("__THEME_BOOT_SCRIPT__", THEME_BOOT_SCRIPT)
    .replace("__THEME_SHARED_CSS__", THEME_SHARED_CSS)
    .replace("__GUARD_CAT_SVG__", GUARD_CAT_SVG)
    .replace("__THEME_SWITCHER_HTML__", THEME_SWITCHER_HTML)
    .replace("__ACCENT_PICKER_HTML__", ACCENT_PICKER_HTML)
    .replace("__THEME_WIDGET_JS__", THEME_WIDGET_JS)
)
