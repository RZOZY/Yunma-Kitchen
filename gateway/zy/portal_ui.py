"""雲妈小锅饭 Community Portal UI (Full-screen Gate View, Discord OAuth2 verification, Meal-ticket Renewal, SillyTavern guide).

Implements docs/PORTAL_AUTH_CONTRACT.md strictly:
- Initializes via `GET /api/portal/me` inside a clean transition view (`#bootView`).
- On HTTP 401, renders the full-screen `#gateView` in-place (never redirects URL, never calls
  `/api/portal/status`, never exposes model buckets, `/v1` Base URL, or Key lookup inputs).
- On HTTP 200 (`logged_in: true`), enters `#portalView`, renders the meal-ticket (`activation`)
  renewal card, personal API Key, daily quota, and fetches `GET /api/portal/status` in parallel.
- Permanently removes the deprecated免登录查 Key (`POST /api/portal/lookup-key` -> 410 Gone).
"""

from __future__ import annotations

from .ui_theme import (
    ACCENT_PICKER_HTML,
    BRAND_CAT_HTML,
    FAVICON_LINK_HTML,
    SLEEPY_CAT_SVG,
    THEME_BOOT_SCRIPT,
    THEME_SHARED_CSS,
    THEME_SWITCHER_HTML,
    THEME_WIDGET_JS,
)

PORTAL_HTML = (
    r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="default" />
<meta name="theme-color" content="#eef7f4" />
<title>雲妈小锅饭</title>
__FAVICON_LINK_HTML__
__THEME_BOOT_SCRIPT__
<style>
__THEME_SHARED_CSS__

  body { min-height: 100vh; }

  /* Notice Banners */
  .notice {
    padding: 11px 14px; border-radius: 13px; margin-bottom: 12px; font-size: 0.85rem; line-height: 1.55;
    border: 1px solid var(--border); background: var(--surface);
    display: flex; align-items: flex-start; gap: 10px;
  }
  .notice svg { width: 16px; height: 16px; flex-shrink: 0; margin-top: 2px; stroke: currentColor; fill: none; stroke-width: 1.9; stroke-linecap: round; stroke-linejoin: round; }
  .notice-err { background: var(--err-soft); border-color: rgba(214, 54, 56, 0.28); color: var(--err); }
  .notice-warn { background: var(--warn-soft); border-color: rgba(200, 113, 8, 0.28); color: var(--warn); }
  .notice-info { background: var(--primary-soft); border-color: var(--primary-border); color: var(--primary-ink); }
  .notice-ok { background: var(--ok-soft); border-color: rgba(23, 138, 87, 0.26); color: var(--ok); }

  /* ==================== 0. Boot Transition View ==================== */
  .gate-shell {
    min-height: 100vh; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    padding: 24px 16px 40px; position: relative; overflow: hidden;
  }
  .gate-shell::before {
    content: ""; position: fixed; inset: -20% -10% auto; height: 60vh; pointer-events: none; z-index: 0;
    background: radial-gradient(ellipse 56% 52% at 50% 34%, var(--primary-soft), transparent 72%);
  }
  .gate-theme-float {
    position: fixed; top: 16px; right: 16px; z-index: 10;
  }
  .boot-box {
    position: relative; z-index: 1; display: flex; flex-direction: column;
    align-items: center; gap: 14px; text-align: center;
  }
  .boot-cat-pad {
    width: 72px; height: 72px; border-radius: 20px;
    background: linear-gradient(145deg, var(--primary-soft), var(--surface-high));
    border: 1px solid var(--primary-border);
    display: inline-flex; align-items: flex-end; justify-content: center; overflow: hidden;
    animation: bootBreath 2s ease-in-out infinite;
  }
  .boot-cat-img { width: 88%; height: 88%; }
  .boot-text { font-size: 0.9rem; font-weight: 500; color: var(--muted); letter-spacing: 0.01em; }
  .boot-bar {
    width: 148px; height: 4px; border-radius: 999px; background: var(--track);
    overflow: hidden; position: relative;
  }
  .boot-bar::after {
    content: ""; position: absolute; inset: 0 auto 0 0; width: 42%;
    border-radius: 999px; background: var(--primary);
    animation: bootSlide 1.15s ease-in-out infinite;
  }
  @keyframes bootBreath {
    0%, 100% { transform: translateY(0) scale(1); }
    50% { transform: translateY(-2px) scale(1.03); }
  }
  @keyframes bootSlide {
    0% { transform: translateX(-110%); }
    100% { transform: translateX(260%); }
  }
  @media (prefers-reduced-motion: reduce) {
    .boot-cat-pad, .boot-bar::after { animation: none; }
    .boot-bar::after { width: 60%; left: 20%; }
  }

  /* ==================== 1. Full-Screen Gate View (401) ==================== */
  .gate-card {
    position: relative; z-index: 1; width: 100%; max-width: 448px;
    background: var(--glass-bg);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    border-radius: 24px; padding: 34px 28px 26px;
    box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass, var(--shadow-pop));
  }
  .gate-hero {
    display: flex; flex-direction: column; align-items: center; text-align: center;
    gap: 10px; margin-bottom: 20px;
  }
  .gate-cat-pad {
    width: 92px; height: 92px; border-radius: 24px;
    background: linear-gradient(150deg, var(--primary-soft), var(--surface-high));
    border: 1px solid var(--primary-border);
    display: inline-flex; align-items: flex-end; justify-content: center;
    overflow: hidden; box-shadow: 0 6px 18px rgba(20, 150, 136, 0.12);
    transition: transform .2s cubic-bezier(.34,1.56,.64,1);
  }
  .gate-cat-pad:hover { transform: translateY(-2px) scale(1.03); }
  .gate-cat-img { width: 88%; height: 88%; }
  .gate-title-row {
    display: flex; align-items: center; justify-content: center; margin-top: 2px;
  }
  .gate-title { margin: 0; font-size: 1.4rem; font-weight: 700; letter-spacing: -0.02em; }
  .gate-rules {
    background: var(--surface-low); border: 1px solid var(--border);
    border-radius: 14px; padding: 13px 15px; margin-bottom: 20px;
    display: flex; flex-direction: column; gap: 9px;
  }
  .gate-rule {
    display: flex; align-items: flex-start; gap: 9px;
    font-size: 0.82rem; color: var(--muted); line-height: 1.55;
  }
  .gate-rule-ic {
    display: inline-flex; align-items: center; justify-content: center;
    height: 1.55em; flex-shrink: 0;
  }
  .gate-rule-ic svg {
    width: 15px; height: 15px; display: block;
    stroke: var(--primary-ink); fill: none; stroke-width: 1.9; stroke-linecap: round; stroke-linejoin: round;
  }
  .gate-rule b { color: var(--text); font-weight: 600; }
  .gate-cta {
    width: 100%; height: 46px; border-radius: 12px; font-size: 0.94rem; font-weight: 600;
    gap: 9px; justify-content: center; text-decoration: none;
  }
  .gate-cta svg { width: 18px; height: 18px; fill: currentColor; flex-shrink: 0; }
  .gate-cta.disabled, .gate-cta[aria-disabled="true"] {
    opacity: 0.52; pointer-events: none; filter: grayscale(0.35);
  }
  .maint-banner {
    display: flex; align-items: flex-start; gap: 11px;
    padding: 13px 15px; border-radius: 16px; margin-bottom: 14px;
    background: var(--liquid-sheen), color-mix(in srgb, var(--warn) 12%, var(--liquid-bg, var(--surface)));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid color-mix(in srgb, var(--warn) 42%, var(--glass-border));
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), var(--shadow-glass);
    color: var(--text); text-align: left;
  }
  .maint-banner svg {
    width: 18px; height: 18px; stroke: var(--warn); fill: none; stroke-width: 1.9;
    stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; margin-top: 2px;
  }
  .maint-banner-body { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 3px; }
  .maint-banner-title { font-size: 0.88rem; font-weight: 700; color: var(--text); display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .maint-banner-msg { font-size: 0.8rem; color: var(--muted); line-height: 1.5; word-break: break-word; }
  .gate-foot {
    margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: center; gap: 10px;
    font-size: 0.78rem; color: var(--muted); text-align: center;
  }

  /* ==================== 2. Authenticated 4-Page Portal App Shell (HTTP 200) ==================== */
  .portal-shell {
    display: flex; min-height: 100vh; width: 100%;
  }
  nav.p-side {
    width: 200px; flex-shrink: 0; background: var(--side); border-right: 1px solid var(--outline-variant, var(--border));
    padding: 18px 10px 14px; display: flex; flex-direction: column; gap: 6px;
    position: sticky; top: 0; height: 100vh; overflow-y: auto;
  }
  .p-side-brand {
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; gap: 8px; padding: 4px 4px 14px;
    border-bottom: 1px solid var(--border); margin-bottom: 6px;
  }
  .p-side-brand-row { display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; }
  .p-side-brand .brand-cat { width: 40px; height: 40px; border-radius: 13px; }
  .p-side-brand h1 { margin: 0; font-size: 1.05rem; font-weight: 700; letter-spacing: -0.01em; line-height: 1.25; }
  .p-nav-list { display: flex; flex-direction: column; gap: 4px; margin: auto 0; width: 100%; }
  .p-nav-btn {
    appearance: none; width: 100%; text-align: center; position: relative;
    background: transparent; border: none; box-shadow: none; outline: none; color: var(--muted);
    height: 40px; padding: 0 16px; border-radius: 10px; cursor: pointer;
    font-size: 0.87rem; font-weight: 600; line-height: 1; white-space: nowrap; letter-spacing: 0.01em;
    display: flex; align-items: center; justify-content: center; gap: 8px;
    transition: background .16s var(--ease-press, ease), color .16s ease, transform .12s var(--ease-press, ease);
  }
  .p-nav-btn::before {
    content: ""; position: absolute; left: 3px; top: 50%;
    width: 3px; height: 16px; margin-top: -8px; border-radius: 3px;
    background: var(--primary); opacity: 0; transform: scaleY(0.4);
    transition: opacity .18s ease, transform .2s var(--ease-press, ease);
  }
  .p-nav-label { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .p-nav-btn:hover { background: var(--surface-high); color: var(--text); }
  .p-nav-btn:active { transform: scale(0.985); }
  .p-nav-btn.active {
    background: var(--primary-soft); color: var(--primary-ink);
  }
  .p-nav-btn.active::before { opacity: 1; transform: scaleY(1); }
  .p-nav-btn:focus-visible { box-shadow: 0 0 0 2px var(--primary-border); }
  #navBadgeTicket, #navBadgeRep {
    position: absolute; right: 12px; top: 50%; transform: translateY(-50%);
    display: inline-flex; align-items: center; line-height: 0;
  }
  #navBadgeTicket:empty, #navBadgeRep:empty { display: none; }

  /* Monochrome inline glyphs (replaces colour emoji) */
  .ico {
    width: 15px; height: 15px; flex-shrink: 0; display: inline-block; vertical-align: -2.5px;
    stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
    margin-right: 4px;
  }
  .badge .ico, .seed-pill .ico { width: 13px; height: 13px; margin-right: 0; vertical-align: -2px; }
  button > .ico:only-child { margin-right: 0; width: 16px; height: 16px; }
  .p-nav-dot {
    width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; display: inline-block;
  }
  .p-nav-dot.ok { background: var(--ok); }
  .p-nav-dot.err { background: var(--err); }
  .p-side-foot {
    padding-top: 12px; border-top: 1px solid var(--border);
    display: flex; flex-direction: column; align-items: center; gap: 9px;
  }
  .p-side-foot > * { max-width: 100%; }
  .p-side-legal {
    display: flex; align-items: center; justify-content: center; gap: 6px;
    font-size: 0.7rem; color: var(--muted); opacity: 0.85; padding-top: 2px;
  }
  .p-side-legal a { color: inherit; text-decoration: none; white-space: nowrap; }
  .p-side-legal a:hover { color: var(--primary-ink); text-decoration: underline; }
  .p-side-foot .theme-seg { width: 100%; justify-content: space-between; }
  .p-side-foot .theme-seg button { flex: 1; justify-content: center; }
  .p-main {
    flex: 1; min-width: 0; padding: 24px 28px 64px;
    display: flex; flex-direction: column; align-items: center;
  }
  .p-stage { width: 100%; max-width: 1040px; }
  .p-page { display: none; animation: pFadeIn .16s ease; }
  .p-page.active { display: block; }
  @keyframes pFadeIn {
    from { opacity: 0; transform: translateY(4px); }
    to { opacity: 1; transform: translateY(0); }
  }
  .p-page-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    flex-wrap: wrap; margin-bottom: 14px;
  }
  .p-page-head h2 { margin: 0; font-size: 1.2rem; font-weight: 700; letter-spacing: -0.01em; }

  /* Mobile Header & Bottom/Top Pill Nav */
  .p-mob-top { display: none; }
  .p-mob-nav { display: none; }
  @media (max-width: 859px) {
    .portal-shell { flex-direction: column; }
    nav.p-side { display: none; }
    .p-mob-top {
      display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
      padding: 10px 14px; background: var(--glass-bg);
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border: 0; border-bottom: 1px solid var(--glass-border); box-shadow: inset 0 1px 0 var(--glass-rim);
      position: sticky; top: 0; z-index: 40;
    }
    .p-mob-top .brand-cat { width: 34px; height: 34px; border-radius: 10px; }
    .p-mob-nav {
      display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 4px;
      padding: 8px 8px; background: var(--glass-bg);
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border: 0; border-bottom: 1px solid var(--glass-border); box-shadow: inset 0 1px 0 var(--glass-rim);
      position: sticky; top: 55px; z-index: 39;
    }
    .p-mob-nav .p-nav-btn {
      justify-content: center; gap: 4px; min-width: 0;
      height: 34px; padding: 0 4px; border-radius: 999px; font-size: 0.72rem; text-align: center; white-space: nowrap;
    }
    .p-mob-nav .p-nav-btn::before { display: none; }
    .p-main { padding: 16px 12px 56px; }
  }

  /* ==================== Page 5: 调用记录 (GGGateway Records.kt) ==================== */
  .rec-head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .rec-seg {
    display: inline-flex; align-items: center; padding: 3px; gap: 2px; border-radius: 999px;
    background: var(--surface-high); border: 1px solid var(--outline-variant, var(--border));
  }
  .rec-seg button {
    appearance: none; border: 0; background: transparent; color: var(--muted);
    height: 30px; padding: 0 14px; border-radius: 999px; font-size: 0.8rem; font-weight: 600;
    cursor: pointer; white-space: nowrap; display: inline-flex; align-items: center; justify-content: center; gap: 5px;
    transition: background .2s var(--ease-press, ease), color .2s ease, box-shadow .2s ease, transform .12s var(--ease-press, ease);
  }
  .rec-seg button:hover { color: var(--text); }
  .rec-seg button:active { transform: scale(0.97); }
  .rec-seg button.active { background: var(--surface); color: var(--primary-ink); box-shadow: var(--shadow-seg, 0 3px 8px rgba(0,0,0,.12)); }
  html[data-theme-mode="dark"] .rec-seg button.active { background: var(--surface-highest, var(--surface)); }
  .rec-seg .cnt { font-variant-numeric: tabular-nums; opacity: 0.75; font-weight: 500; }
  .rec-seg-full { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); width: 100%; margin-top: 12px; }
  .rec-search { position: relative; }
  .rec-search .ico { position: absolute; left: 12px; top: 50%; transform: translateY(-50%); margin: 0; color: var(--muted); pointer-events: none; }
  .rec-search input { height: 40px; padding: 0 38px 0 36px; border-radius: 12px; }
  .rec-search-clear {
    position: absolute; right: 6px; top: 50%; transform: translateY(-50%);
    width: 28px; height: 28px; border-radius: 50%; border: 0; background: transparent;
    color: var(--muted); cursor: pointer; font-size: 1.1rem; line-height: 1; padding: 0;
  }
  .rec-search-clear:hover { background: var(--surface-high); color: var(--text); }
  .rec-filter-row { display: flex; align-items: flex-start; gap: 10px; margin-top: 10px; min-width: 0; }
  .rec-filter-lbl { flex-shrink: 0; width: 30px; font-size: 0.75rem; color: var(--muted); font-weight: 600; line-height: 28px; }
  .rec-pills { display: flex; flex-wrap: wrap; gap: 6px; min-width: 0; }
  .rec-pill {
    appearance: none; height: 28px; padding: 0 11px; border-radius: 999px; max-width: 100%;
    border: 1px solid var(--outline-variant, var(--border)); background: var(--surface-low); color: var(--muted);
    font-size: 0.76rem; font-weight: 600; cursor: pointer; white-space: nowrap;
    display: inline-flex; align-items: center; gap: 4px; overflow: hidden; text-overflow: ellipsis;
    transition: background .14s ease, color .14s ease, border-color .14s ease, transform .12s var(--ease-press, ease);
  }
  .rec-pill:hover { color: var(--text); background: var(--surface-high); }
  .rec-pill:active { transform: scale(0.97); }
  .rec-pill.active { background: var(--primary-soft); border-color: var(--primary-border); color: var(--primary-ink); }
  .rec-pill .cnt { opacity: 0.7; font-variant-numeric: tabular-nums; font-weight: 500; }
  .rec-active {
    display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
    margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border);
  }
  .rec-active:empty { display: none; }
  .rec-chip {
    display: inline-flex; align-items: center; gap: 2px; height: 26px; padding: 0 3px 0 10px;
    border-radius: 999px; background: var(--primary-soft); color: var(--primary-ink);
    font-size: 0.74rem; font-weight: 600; max-width: 100%; min-width: 0;
  }
  .rec-chip span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rec-chip button {
    appearance: none; border: 0; background: transparent; color: inherit; flex-shrink: 0;
    width: 20px; height: 20px; border-radius: 50%; cursor: pointer; font-size: 0.95rem; line-height: 1; padding: 0;
  }
  .rec-chip button:hover { background: var(--primary-border); }
  .rec-clear-all {
    appearance: none; border: 0; background: transparent; color: var(--muted);
    font-size: 0.75rem; font-weight: 600; cursor: pointer; padding: 4px 6px; border-radius: 8px;
  }
  .rec-clear-all:hover { color: var(--err); background: var(--err-soft); }
  .rec-stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 14px; }
  @media (max-width: 720px) { .rec-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .rec-stat {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    padding: 13px 14px; box-shadow: var(--shadow-card); display: flex; flex-direction: column; gap: 3px; min-width: 0;
  }
  .rec-stat-lbl { font-size: 0.74rem; color: var(--muted); font-weight: 600; }
  .rec-stat-val { font-size: 1.22rem; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.25; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .rec-stat-val small { font-size: 0.76rem; font-weight: 500; color: var(--muted); margin-left: 3px; }
  .rec-stat-sub { font-size: 0.72rem; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .rec-day { margin-bottom: 14px; }
  .rec-day-head {
    position: sticky; top: 0; z-index: 5; display: flex; align-items: center; justify-content: space-between;
    padding: 8px 4px 6px; font-size: 0.78rem; font-weight: 600; color: var(--muted); background: var(--bg);
  }
  .rec-day-head .cnt { font-size: 0.72rem; font-variant-numeric: tabular-nums; opacity: 0.8; font-weight: 500; }
  @media (max-width: 859px) { .rec-day-head { top: 105px; } }
  .rec-group {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    overflow: hidden; box-shadow: var(--shadow-card);
  }
  .rec-row { position: relative; padding: 11px 16px; display: flex; flex-direction: column; gap: 6px; min-width: 0; }
  .rec-row + .rec-row::before { content: ""; position: absolute; top: 0; left: 16px; right: 0; height: 1px; background: var(--border); }
  .rec-top { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .rec-top .badge { flex-shrink: 0; }
  .rec-model {
    flex: 1; min-width: 0; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.82rem; font-weight: 700; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .rec-time { flex-shrink: 0; font-size: 0.75rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .rec-meta { display: flex; flex-wrap: wrap; gap: 5px; min-width: 0; }
  .rec-meta .badge { font-size: 0.69rem; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
  .rec-split { display: flex; align-items: stretch; background: var(--surface-low); border-radius: 10px; padding: 7px 0; }
  .rec-split > div { flex: 1; min-width: 0; text-align: center; display: flex; flex-direction: column; gap: 2px; }
  .rec-split > div + div { border-left: 1px solid var(--border); }
  .rec-split .l { font-size: 0.69rem; color: var(--muted); }
  .rec-split .v { font-size: 0.88rem; font-weight: 700; font-variant-numeric: tabular-nums; color: var(--text); }
  .rec-err {
    font-size: 0.78rem; color: var(--err); background: var(--err-soft); border-radius: 10px;
    padding: 7px 10px; line-height: 1.5; word-break: break-word;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .rec-foot { font-size: 0.73rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .rec-more { display: flex; justify-content: center; margin: 4px 0 12px; }
  .rec-loading { text-align: center; padding: 28px 12px; font-size: 0.82rem; color: var(--muted); }

  /* Apply Modal / Sheet */
  html.modal-open, html.modal-open body,
  html:has(.p-modal-bg.open), html:has(.p-modal-bg.open) body {
    overflow: hidden !important; overscroll-behavior: none;
  }
  .p-modal-bg {
    position: fixed; inset: 0; background: var(--backdrop); backdrop-filter: blur(3px);
    display: none; align-items: flex-start; justify-content: center;
    padding: max(14px, env(safe-area-inset-top)) 12px max(14px, env(safe-area-inset-bottom));
    box-sizing: border-box;
    overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior: contain;
    z-index: 300;
  }
  .p-modal-bg.open { display: flex; }
  .p-modal {
    width: 100%; max-width: 540px; margin: auto;
    max-height: calc(100vh - 28px);
    max-height: calc(100dvh - 28px - env(safe-area-inset-top) - env(safe-area-inset-bottom));
    overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior: contain;
    box-sizing: border-box;
    background: var(--glass-bg);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    border-radius: 22px; padding: 20px 22px;
    box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass, var(--shadow-pop));
  }
  @media (max-width: 640px) {
    .p-modal-bg { align-items: flex-end; padding: max(12px, env(safe-area-inset-top)) 0 0; }
    .p-modal { margin: 0; max-width: 100%; max-height: calc(100dvh - env(safe-area-inset-top) - 12px); border-radius: 22px 22px 0 0; padding: 18px 16px calc(24px + env(safe-area-inset-bottom)); }
  }

  /* Reputation Sunshine Rules & KPI */
  .rep-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .rep-kpi {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    padding: 15px 16px; text-align: center; box-shadow: var(--shadow-card); min-width: 0;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px;
  }
  .rep-rules-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .rep-rule-tile {
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    padding: 13px 15px; display: flex; flex-direction: column; gap: 4px; min-width: 0;
  }
  .rep-rule-tile b { font-size: 0.86rem; color: var(--text); display: inline-flex; align-items: center; gap: 2px; }
  .rep-rule-tile b .ico { color: var(--primary-ink); }
  .rep-rule-tile span { font-size: 0.78rem; color: var(--muted); line-height: 1.5; }

  .user-chip {
    display: inline-flex; align-items: center; gap: 7px;
    padding: 4px 10px 4px 5px; border-radius: 999px;
    background: var(--surface); border: 1px solid var(--border);
    font-size: 0.81rem; font-weight: 600; max-width: 100%;
  }
  .user-avatar {
    width: 24px; height: 24px; border-radius: 50%; object-fit: cover; flex-shrink: 0;
    background: var(--primary-soft); color: var(--primary-ink);
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 0.72rem; font-weight: 700;
  }
  .user-chip-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  /* Meal-ticket Activation Card */
  .ticket-card {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    border-radius: 18px; padding: 15px 18px; margin-bottom: 14px;
    background: var(--surface); border: 1px solid var(--primary-border);
    box-shadow: var(--shadow-card);
  }
  .ticket-card.expired {
    background: var(--err-soft); border-color: rgba(214, 54, 56, 0.34);
  }
  .ticket-main { flex: 1; min-width: 230px; display: flex; flex-direction: column; gap: 4px; }
  .ticket-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .ticket-title { font-size: 0.94rem; font-weight: 700; color: var(--text); }
  .ticket-card.expired .ticket-title { color: var(--err); }
  .ticket-countdown { font-size: 0.85rem; font-weight: 600; color: var(--primary-ink); }
  .ticket-card.expired .ticket-countdown { color: var(--err); }
  .ticket-note { font-size: 0.79rem; color: var(--muted); line-height: 1.45; }
  .ticket-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; flex-wrap: wrap; }

  /* GGGateway Dashboard Hero Endpoint Row */
  .endpoint-hero {
    display: flex; flex-direction: column; gap: 6px;
  }
  .ep-top-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: nowrap;
  }
  .ep-top-row .ep-label { margin-bottom: 0; white-space: nowrap; }
  .ep-top-row .btn { flex-shrink: 0; white-space: nowrap; }
  .endpoint-click {
    display: block; min-width: 0; cursor: pointer; padding: 4px 6px; margin: -2px -6px -4px;
    border-radius: 10px; transition: background .14s ease;
  }
  .endpoint-click:hover { background: var(--surface-low); }
  .ep-label {
    font-size: 0.75rem; font-weight: 600; color: var(--muted);
    display: inline-flex; align-items: center; gap: 5px; margin-bottom: 3px;
  }
  .ep-label svg { width: 12.5px; height: 12.5px; stroke: currentColor; fill: none; stroke-width: 1.8; }
  .ep-url {
    font-size: 1.16rem; font-weight: 700; letter-spacing: -0.01em;
    word-break: break-all; line-height: 1.3;
  }
  .ep-url .ep-proto { color: var(--muted); font-weight: 500; }
  .ep-url .ep-path { color: var(--primary-ink); }

  /* Key & Copy Rows */
  .kv-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }
  .code-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    background: var(--surface-low); border: 1px solid var(--border);
    border-radius: 11px; padding: 9px 12px; font-size: 0.86rem; word-break: break-all;
  }
  .code-bar .code-txt { flex: 1; min-width: 0; font-weight: 500; }

  /* Quota & Pool Cards Grid (Centered, Single-Line Titles) */
  .metric-split .metric-col { text-align: center; }
  .grid-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(236px, 1fr)); gap: 10px; }
  .stat-tile {
    background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
    padding: 15px 15px; box-shadow: var(--shadow-card);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; gap: 7px; min-height: 114px; min-width: 0;
  }
  .stat-top {
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    gap: 5px; width: 100%; min-width: 0;
  }
  .stat-name {
    font-size: 0.8rem; font-weight: 600; line-height: 1.3;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .stat-num { font-size: 1.2rem; font-weight: 700; line-height: 1.2; font-variant-numeric: tabular-nums; }
  .bar-track { width: 100%; height: 5px; border-radius: 999px; background: var(--track); overflow: hidden; margin-top: 2px; }
  .bar-fill { height: 100%; border-radius: 999px; background: var(--primary); transition: width .28s ease; }
  .bar-fill.warn { background: var(--warn); }
  .bar-fill.err { background: var(--err); }

  /* ==================== 4-Window Lottery Hall (FlClash M3 Mint Teal) ==================== */
  .lot-timeline {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 8px; margin-bottom: 14px;
  }
  .lot-win-pill {
    border-radius: 14px; padding: 10px 12px; text-align: center;
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border));
    transition: background .18s ease, border-color .18s ease;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 3px;
    min-width: 0;
  }
  .lot-win-pill.w-open {
    background: var(--primary-soft); border-color: var(--primary-border);
    box-shadow: 0 0 0 3px var(--primary-soft), var(--shadow-card);
  }
  .lot-win-pill.w-settled { opacity: 0.82; }
  .lot-win-title {
    font-size: 0.83rem; font-weight: 700; color: var(--text);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .lot-win-sub { font-size: 0.74rem; color: var(--muted); white-space: nowrap; display: inline-flex; align-items: center; }
  .lot-banner {
    background: linear-gradient(150deg, var(--primary-soft), var(--surface-lowest, var(--surface)) 82%);
    border: 1px solid var(--primary-border); border-radius: 18px; box-shadow: var(--shadow-card);
    padding: 16px 18px; margin-bottom: 14px; text-align: center;
    display: flex; flex-direction: column; align-items: center; gap: 8px;
  }
  .lot-banner.closed {
    background: var(--surface); border-color: var(--outline-variant, var(--border));
  }
  .lot-cd-title { font-size: 0.96rem; font-weight: 700; color: var(--text); }
  .lot-cd-clock {
    font-size: 1.65rem; font-weight: 800; color: var(--primary-ink);
    letter-spacing: 0.02em; font-variant-numeric: tabular-nums; line-height: 1.15;
  }
  .lot-meta-row {
    display: flex; align-items: center; justify-content: center; gap: 8px; flex-wrap: wrap;
  }
  .seed-pill {
    display: inline-flex; align-items: center; gap: 5px; font-size: 0.73rem;
    padding: 3px 9px; border-radius: 999px; background: var(--surface-low);
    border: 1px solid var(--border); color: var(--muted); cursor: pointer; white-space: nowrap;
    transition: border-color .14s ease, color .14s ease, transform .12s var(--ease-press, ease);
  }
  .seed-pill:active { transform: scale(0.97); }
  .seed-pill:hover { border-color: var(--primary-border); color: var(--primary-ink); }

  /* Active Bowl Ticket Card */
  .bowl-card {
    background: linear-gradient(155deg, var(--primary-soft), var(--surface-lowest, var(--surface)) 78%);
    border: 1px solid var(--primary-border); border-radius: 18px;
    padding: 18px 20px; margin-bottom: 14px; box-shadow: var(--shadow-card);
    display: flex; flex-direction: column; align-items: center; text-align: center; gap: 9px;
  }
  .bowl-model {
    font-size: 1.05rem; font-weight: 700; color: var(--text);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .bowl-num { font-size: 1.55rem; font-weight: 800; color: var(--primary-ink); font-variant-numeric: tabular-nums; line-height: 1.15; }
  .bowl-warn { font-size: 0.78rem; color: var(--muted); max-width: 560px; line-height: 1.55; }
  .bowl-actions { display: flex; align-items: center; justify-content: center; gap: 10px; flex-wrap: wrap; margin-top: 2px; }

  /* Standard pg-* Model Pool Heat & Application Grid */
  .lot-pool-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(236px, 1fr)); gap: 10px; }
  .lot-pool-card {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    padding: 14px 14px; cursor: pointer; box-shadow: var(--shadow-card);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; gap: 6px; min-height: 148px; min-width: 0;
    transition: border-color .16s ease, background .16s ease, transform .16s var(--ease-press, ease), box-shadow .16s ease;
  }
  .lot-pool-card:hover { border-color: var(--primary-border); transform: translateY(-1px); }
  .lot-pool-card:active { transform: scale(0.985); }
  .lot-pool-card.selected { background: var(--primary-soft); border-color: var(--primary); box-shadow: 0 0 0 3px var(--primary-soft); }
  .lot-pool-card.applied { border-color: var(--ok); }
  .lot-pool-name {
    font-size: 0.8rem; font-weight: 700; color: var(--text);
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .lot-pool-avail { font-size: 1.28rem; font-weight: 800; color: var(--primary-ink); font-variant-numeric: tabular-nums; line-height: 1.2; }
  .lot-pool-sub { font-size: 0.76rem; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .lot-pool-tags { display: flex; align-items: center; justify-content: center; gap: 5px; flex-wrap: wrap; }

  /* Interactive Quota Slider & Real-time Weight Calculator */
  .lot-apply-box {
    margin-top: 12px; background: var(--surface); border: 1.5px solid var(--primary-border);
    border-radius: 18px; padding: 18px 20px; box-shadow: var(--shadow-card);
  }
  .lot-apply-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .lot-slider-row {
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin: 10px 0 12px;
  }
  .lot-range {
    flex: 1; min-width: 180px; accent-color: var(--primary); cursor: pointer;
    padding: 0; border: 0; background: transparent;
  }
  .lot-range:focus { box-shadow: none; }
  .lot-calc-strip {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px;
    margin: 12px 0 14px;
  }
  .lot-calc-tile {
    background: var(--surface-low); border: 1px solid var(--border); border-radius: 14px;
    padding: 11px 12px; text-align: center; display: flex; flex-direction: column; align-items: center; gap: 3px;
  }
  .lot-calc-lbl { font-size: 0.74rem; color: var(--muted); }
  .lot-calc-val { font-size: 1.15rem; font-weight: 700; font-variant-numeric: tabular-nums; color: var(--text); }

  /* Penalty & Appeal Card */
  .appeal-card {
    background: var(--surface); border: 1.5px solid rgba(214, 54, 56, 0.28);
    border-radius: 18px; padding: 16px 18px; margin-bottom: 14px; box-shadow: var(--shadow-card);
  }
  .pen-item {
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border)); border-radius: 12px;
    padding: 10px 13px; font-size: 0.8rem; margin-bottom: 8px; min-width: 0;
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }

  /* GGGateway FunctionChoices Horizontal Segmented Selector */
  .choice-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; margin-bottom: 14px; }
  .choice-btn {
    appearance: none; text-align: left; cursor: pointer;
    padding: 11px 13px; border-radius: 12px;
    background: var(--surface-low); color: var(--muted);
    border: 1px solid var(--outline-variant, var(--border)); min-width: 0;
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    transition: background .16s ease, border-color .16s ease, color .16s ease, transform .12s var(--ease-press, ease), box-shadow .16s ease;
  }
  .choice-btn:hover { color: var(--text); background: var(--surface-high); }
  .choice-btn:active { transform: scale(0.985); }
  .choice-btn.active {
    background: var(--surface-lowest, var(--surface)); color: var(--primary-ink);
    border-color: var(--primary-border); box-shadow: var(--shadow-seg, var(--shadow-card));
  }
  .choice-btn .c-title { font-size: 0.86rem; font-weight: 600; display: block; }
  .choice-btn .c-sub { font-size: 0.75rem; opacity: 0.82; display: block; margin-top: 2px; }

  /* Clean 3-Step List */
  .step-list { list-style: none; padding: 0; margin: 12px 0 0; display: flex; flex-direction: column; gap: 9px; }
  .step-list li {
    display: flex; align-items: flex-start; gap: 10px; font-size: 0.87rem; line-height: 1.58; color: var(--text);
  }
  .step-num {
    width: 21px; height: 21px; border-radius: 6px;
    background: var(--primary-soft); color: var(--primary-ink);
    font-size: 0.75rem; font-weight: 700;
    display: inline-flex; align-items: center; justify-content: center;
    flex-shrink: 0; margin-top: 1px;
  }
  code.inline {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.82em; padding: 1.5px 5px; border-radius: 5px;
    background: var(--surface-high); color: var(--primary-ink);
  }

  @media (max-width: 640px) {
    .gate-card { padding: 28px 20px 22px; border-radius: 18px; }
    .wrap { padding: 16px 12px 48px; }
    .ep-url { font-size: 1.02rem; }
    .v-div { display: none; }
    .ticket-card { padding: 14px; }
    .ticket-actions { width: 100%; }
    .ticket-actions .btn { flex: 1; justify-content: center; }
  }

  /* ==================== Liquid Glass (液态玻璃) unification ==================== */
  .gate-card,
  nav.p-side,
  .p-modal,
  .lot-banner, .bowl-card, .ticket-card {
    background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
  }
  .gate-card, .p-modal {
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), inset 1px 0 0 var(--liquid-edge-top), var(--shadow-glass);
    isolation: isolate;
  }
  .gate-card::after {
    content: ""; position: absolute; inset: 0; border-radius: inherit;
    background: var(--liquid-caustic); pointer-events: none; z-index: -1;
  }
  nav.p-side {
    border-right: 1px solid var(--glass-border);
    box-shadow: inset -1px 0 0 var(--liquid-edge-top), inset 0 1px 0 var(--glass-rim);
  }
  .lot-banner, .bowl-card, .ticket-card {
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-card);
  }
  .lot-banner { background: var(--liquid-caustic), var(--liquid-sheen), linear-gradient(150deg, var(--primary-soft), var(--liquid-bg, var(--surface)) 82%); }
  .bowl-card { background: var(--liquid-caustic), var(--liquid-sheen), linear-gradient(155deg, var(--primary-soft), var(--liquid-bg, var(--surface)) 78%); }
  .lot-banner.closed { background: var(--liquid-sheen), var(--liquid-bg, var(--surface)); }
  .rec-seg {
    background-image: var(--liquid-sheen);
    box-shadow: inset 0 1px 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom);
  }
  .rec-seg button.active { background-image: var(--liquid-sheen); }

  /* Overflow guard: no horizontal scroll at any width */
  html, body { max-width: 100%; overflow-x: clip; }
  .portal-shell, .p-main, .p-stage { overflow-x: clip; }

  /* ==================== Mobile: Liquid Floating Bottom Dock (<= 859px, covers <= 820px) ==================== */
  @media (max-width: 859px) {
    .p-mob-top, .p-mob-bar {
      padding-top: calc(10px + env(safe-area-inset-top));
      padding-left: max(14px, env(safe-area-inset-left));
      padding-right: max(14px, env(safe-area-inset-right));
      background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border-bottom: 1px solid var(--glass-border);
      box-shadow: inset 0 -1px 0 var(--liquid-edge-bottom), 0 6px 18px -12px rgba(0, 0, 0, 0.25);
    }
    .p-mob-nav {
      position: fixed; top: auto; left: 10px; right: 10px;
      bottom: calc(10px + env(safe-area-inset-bottom)); z-index: 60;
      display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px;
      padding: 5px; border-radius: 999px;
      background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border: 1px solid var(--glass-border);
      box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), inset 1px 0 0 var(--liquid-edge-top), var(--shadow-glass);
    }
    .p-mob-nav .p-nav-btn {
      min-height: 40px; height: 40px; padding: 0 2px; border-radius: 999px;
      justify-content: center; align-items: center; text-align: center;
      font-size: 0.72rem; white-space: nowrap; min-width: 0;
    }
    .p-mob-nav .p-nav-btn.active {
      background: var(--liquid-sheen), var(--primary-soft);
      box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-seg);
    }
    .p-main { padding-bottom: calc(86px + env(safe-area-inset-bottom)); }
    .rec-day-head { top: calc(56px + env(safe-area-inset-top)); }
    .toast {
      left: 16px; right: 16px; text-align: center;
      bottom: calc(76px + env(safe-area-inset-bottom));
    }
  }
  @media (max-width: 640px) {
    .p-modal { padding-bottom: calc(24px + env(safe-area-inset-bottom)); }
  }

  /* ==================== Mobile portrait ergonomics (<= 768px) ==================== */
  @media (max-width: 768px) {
    input, textarea, select { font-size: 16px !important; }
    .btn-primary, .btn.btn-primary, .btn-tonal, button.submit { min-height: 42px; }
    .btn-sm.btn-primary, .btn-sm.btn-tonal { min-height: 38px; }
    .code-bar, pre, .p-page table {
      max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; overscroll-behavior-x: contain;
    }
    .p-page table { display: block; }
    .p-page-head { gap: 8px; }
    .rec-head-actions { width: 100%; }
    .rec-head-actions .rec-seg { flex: 1; min-width: 0; }
    .rec-head-actions .rec-seg button { flex: 1; padding: 0 8px; }
  }

  /* ==================== Liquid Glass v2 (液态玻璃) — every portal surface ==================== */
  .card, .inset-group,
  .rec-stat, .rec-group, .rep-kpi, .stat-tile,
  .lot-pool-card, .lot-apply-box, .appeal-card, .user-chip,
  .lot-banner.closed {
    background: var(--liquid-sheen), var(--liquid-bg, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
  }
  .card, .inset-group, .rec-stat, .rec-group, .rep-kpi, .stat-tile, .lot-pool-card, .lot-banner.closed, .user-chip {
    border-color: var(--glass-border);
  }
  .lot-pool-card.selected { background: var(--liquid-sheen), var(--primary-soft); }
  .lot-pool-card:hover { box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass), 0 0 0 3px var(--primary-soft); }
  .lot-pool-card:active, .choice-btn:active, .seed-pill:active, .rec-pill:active { filter: brightness(1.04); }
  nav.p-side {
    background: var(--liquid-sheen), var(--liquid-bg-soft, var(--liquid-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
  }
  /* Inner tiles: translucent wells (no nested blur) */
  .rep-rule-tile, .pen-item, .lot-calc-tile, .lot-win-pill, .rec-split, .rec-pill, .seed-pill {
    background: color-mix(in srgb, var(--surface-low) 55%, transparent);
    border-color: var(--glass-border);
  }
  .lot-win-pill.w-open { background: var(--liquid-sheen), var(--primary-soft); }
  .rec-pill.active { background: var(--liquid-sheen), var(--primary-soft); }
  .choice-btn { background: color-mix(in srgb, var(--surface-low) 55%, transparent); border-color: var(--glass-border); }
  .choice-btn:hover { background: color-mix(in srgb, var(--liquid-bg-soft) 70%, transparent); }
  .choice-btn.active {
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface));
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-seg);
  }
  .rec-seg button.active {
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface));
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-seg);
  }
  html[data-theme-mode="dark"] .rec-seg button.active,
  html[data-theme-mode="dark"] .choice-btn.active { background: var(--liquid-sheen), color-mix(in srgb, var(--surface-highest) 78%, transparent); }
  .rec-day-head {
    background: color-mix(in srgb, var(--bg) 62%, transparent);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border-radius: 12px;
  }
  .p-nav-btn.active { background: var(--liquid-sheen), var(--primary-soft); box-shadow: inset 0 1px 0 var(--glass-rim); }
  .p-nav-btn:active { filter: brightness(1.04); }
  .gate-shell::before { opacity: 0.7; }

  /* ==================== Appearance controls (theme + 6 accents) ==================== */
  .gate-theme-float {
    display: flex; flex-direction: column; align-items: flex-end; gap: 8px;
    top: calc(14px + env(safe-area-inset-top)); right: calc(14px + env(safe-area-inset-right));
    max-width: calc(100vw - 28px);
  }
  .p-side-appear {
    width: 100%; display: flex; flex-direction: column; align-items: center; gap: 8px;
    padding: 8px; border-radius: 16px;
    background: color-mix(in srgb, var(--liquid-bg-soft) 70%, transparent);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom);
  }
  .p-side-appear .theme-seg { width: 100%; justify-content: space-between; }
  .p-side-appear .theme-seg button { flex: 1; justify-content: center; }
  .p-side-appear .accent-dots { background: transparent; border-color: transparent; box-shadow: none; -webkit-backdrop-filter: none; backdrop-filter: none; }

  @media (max-width: 859px) {
    .p-mob-top {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: nowrap; gap: 8px;
    }
    .p-mob-top > * { box-sizing: border-box; }
    .p-mob-brand {
      min-width: 0; flex: 1 1 auto; display: flex; align-items: center; gap: 6px; overflow: hidden;
    }
    .p-mob-brand .brand-cat { flex-shrink: 0; }
    .p-mob-title { font-size: 0.98rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
    .p-mob-actions {
      position: relative; flex: 0 0 auto; display: flex; align-items: center; gap: 6px; white-space: nowrap;
    }
    .p-mob-logout { margin-right: 0; }
  }
  .p-appear-btn {
    appearance: none; height: 32px; padding: 0 11px 0 9px; border-radius: 999px; cursor: pointer;
    display: inline-flex; align-items: center; gap: 5px; white-space: nowrap;
    font-size: 0.78rem; font-weight: 600; color: var(--text);
    background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface-low));
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom);
    transition: background .18s ease, transform .12s var(--ease-press, ease), filter .18s ease;
  }
  .p-appear-btn:hover { background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface)); }
  .p-appear-btn:active { transform: scale(0.96); filter: brightness(1.04); }
  .p-appear-btn.active { color: var(--primary-ink); background: var(--liquid-sheen), var(--primary-soft); border-color: var(--primary-border); }
  .p-appear-btn svg { width: 15px; height: 15px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; }
  .p-appear-pop {
    position: absolute; top: calc(100% + 10px); right: 0; z-index: 90;
    width: max-content; max-width: calc(100vw - 24px); min-width: 210px;
    display: flex; flex-direction: column; align-items: stretch; gap: 8px; padding: 12px;
    border-radius: 18px; white-space: normal;
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
    animation: appearIn .18s var(--ease-press, ease);
  }
  .p-appear-pop.hidden { display: none; }
  @keyframes appearIn { from { opacity: 0; transform: translateY(-4px) scale(0.98); } to { opacity: 1; transform: none; } }
  .p-appear-lbl { font-size: 0.72rem; font-weight: 600; color: var(--muted); padding: 0 2px; }
  .p-appear-pop .theme-seg { width: 100%; justify-content: space-between; }
  .p-appear-pop .theme-seg button { flex: 1; justify-content: center; }
  .p-appear-pop .accent-dots { justify-content: space-between; padding: 6px 10px; }
  @media (max-width: 380px) { .p-appear-btn span { display: none; } .p-appear-btn { padding: 0 9px; } }

  @media (max-width: 640px) {
    .gate-shell { padding-top: calc(96px + env(safe-area-inset-top)); }
    .gate-theme-float .accent-dots { padding: 4px 7px; gap: 5px; }
  }
  @media (max-width: 768px) {
    .p-stage, .p-page, .card, .rec-group, .rec-filter-card { max-width: 100%; min-width: 0; }
    .rec-filter-row { flex-wrap: wrap; }
    .rec-pills { flex-wrap: wrap; }
  }

  /* ==================== 个人中心 ==================== */
  .prof-card {
    display: flex; align-items: center; justify-content: center; gap: 14px; flex-wrap: wrap;
    background: var(--liquid-caustic), var(--liquid-sheen), var(--liquid-bg, var(--surface));
  }
  .prof-main { display: flex; align-items: center; justify-content: center; gap: 12px; min-width: 0; flex: 0 1 auto; max-width: 100%; }
  .prof-avatar {
    width: 52px; height: 52px; border-radius: 50%; flex-shrink: 0; overflow: hidden;
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 1.3rem; font-weight: 800; color: var(--primary-ink);
    background: var(--liquid-sheen), var(--primary-soft); border: 1px solid var(--primary-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), var(--shadow-seg);
  }
  .prof-avatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .prof-meta { min-width: 0; display: flex; flex-direction: column; gap: 4px; }
  .prof-name-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
  .prof-name { font-size: 1.05rem; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .prof-sub { font-size: 0.78rem; color: var(--muted); }
  .prof-seg { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); width: 100%; margin-bottom: 14px; }
  .prof-seg button { min-width: 0; padding: 8px 4px; font-size: 0.82rem; }
  .prof-view-note { font-size: 0.78rem; margin: 0 0 10px; }
  .prof-rec-head { justify-content: flex-end; margin-bottom: 10px; }
  @media (max-width: 768px) {
    .prof-card { padding: 12px 14px; }
    .prof-avatar { width: 44px; height: 44px; font-size: 1.12rem; }
  }

  /* ==================== 博弈台 (#p-page-arena) — 液态玻璃 ==================== */
  .arena-stack { display: flex; flex-direction: column; gap: 14px; min-width: 0; max-width: 100%; }
  .arena-card {
    background: var(--liquid-sheen), var(--liquid-bg, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    border-radius: 20px;
    padding: 16px;
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
    min-width: 0; max-width: 100%; box-sizing: border-box;
  }
  .arena-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }
  .arena-title { display: inline-flex; align-items: center; gap: 7px; font-size: 0.96rem; font-weight: 700; color: var(--text); margin: 0; }
  .arena-title .ico { width: 16px; height: 16px; stroke: currentColor; fill: none; stroke-width: 1.9; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; }
  .arena-meta { font-size: 0.78rem; color: var(--muted); display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .arena-live-dot { display: inline-flex; align-items: center; gap: 5px; font-size: 0.74rem; font-weight: 600; color: var(--primary-ink); padding: 2px 9px; border-radius: 999px; background: var(--primary-soft); border: 1px solid var(--primary-border); }
  .arena-live-dot::before { content: ""; width: 6px; height: 6px; border-radius: 999px; background: var(--primary); }
  .arena-live-dot.closed { color: var(--muted); background: color-mix(in srgb, var(--surface-low) 65%, transparent); border-color: var(--glass-border); }
  .arena-live-dot.closed::before { background: var(--muted); }
  .arena-hero { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 1.25fr); gap: 14px; align-items: stretch; }
  .arena-prob-box { display: flex; flex-direction: column; justify-content: space-between; gap: 10px; min-width: 0; padding: 12px 14px; border-radius: 16px; background: color-mix(in srgb, var(--surface-low) 54%, transparent); border: 1px solid var(--glass-border); }
  .arena-prob-row { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
  .arena-prob-big { font-size: clamp(2rem, 5.2vw, 2.85rem); font-weight: 800; line-height: 1.05; letter-spacing: -0.03em; color: var(--primary-ink); font-variant-numeric: tabular-nums; display: inline-block; transition: color .2s ease; }
  @keyframes arenaPulseUp { 0% { transform: scale(1); } 35% { transform: scale(1.07); color: #16a34a; } 100% { transform: scale(1); } }
  @keyframes arenaPulseDown { 0% { transform: scale(1); } 35% { transform: scale(0.95); color: #d97706; } 100% { transform: scale(1); } }
  .arena-prob-big.pulse-up { animation: arenaPulseUp .65s cubic-bezier(0.22, 1.25, 0.36, 1); }
  .arena-prob-big.pulse-down { animation: arenaPulseDown .65s cubic-bezier(0.22, 1.25, 0.36, 1); }
  .arena-delta { font-size: 0.78rem; font-weight: 700; padding: 2px 8px; border-radius: 999px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .arena-delta.up { background: rgba(22, 163, 74, 0.14); color: #15803d; }
  .arena-delta.down { background: rgba(217, 119, 6, 0.16); color: #b45309; }
  html[data-theme-mode="dark"] .arena-delta.up { color: #4ade80; background: rgba(74, 222, 128, 0.15); }
  html[data-theme-mode="dark"] .arena-delta.down { color: #fbbf24; background: rgba(251, 191, 36, 0.15); }
  .arena-kv { display: flex; flex-wrap: wrap; gap: 6px 12px; font-size: 0.78rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .arena-kv b { color: var(--text); font-weight: 650; }
  .arena-ecg-wrap { position: relative; min-width: 0; border-radius: 16px; padding: 10px 12px 6px; background: color-mix(in srgb, var(--surface-low) 54%, transparent); border: 1px solid var(--glass-border); display: flex; flex-direction: column; justify-content: space-between; }
  .arena-ecg-top { display: flex; justify-content: space-between; align-items: center; font-size: 0.72rem; color: var(--muted); margin-bottom: 4px; }
  .arena-ecg-svg { width: 100%; height: 112px; display: block; overflow: visible; }
  .arena-sim-box { margin-top: 12px; padding: 12px 14px; border-radius: 16px; background: color-mix(in srgb, var(--surface-low) 50%, transparent); border: 1px solid var(--glass-border); display: flex; flex-direction: column; gap: 10px; }
  .arena-sim-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: 0.82rem; font-variant-numeric: tabular-nums; }
  .arena-sim-range { width: 100%; accent-color: var(--primary); cursor: pointer; margin: 0; }
  .arena-sim-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
  .arena-sim-btns { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .arena-pools { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 10px; margin-bottom: 12px; }
  .arena-pool-btn {
    text-align: left; cursor: pointer; border-radius: 14px; padding: 10px 12px;
    background: color-mix(in srgb, var(--surface-low) 54%, transparent);
    border: 1px solid var(--glass-border); color: var(--text);
    display: flex; flex-direction: column; gap: 6px; min-width: 0; transition: border-color .18s ease, transform .12s ease, background .18s ease;
    font: inherit;
  }
  .arena-pool-btn:hover { background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface)); }
  .arena-pool-btn:active { transform: scale(0.985); }
  .arena-pool-btn.active { border-color: var(--primary-border); background: var(--liquid-sheen), var(--primary-soft); box-shadow: inset 0 1px 0 var(--glass-rim); }
  .arena-pool-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; min-width: 0; }
  .arena-pool-name { font-size: 0.83rem; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .arena-pool-sub { display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 0.72rem; color: var(--muted); font-variant-numeric: tabular-nums; flex-wrap: wrap; }
  .arena-crowd { font-size: 0.68rem; font-weight: 700; padding: 1px 6px; border-radius: 999px; white-space: nowrap; flex-shrink: 0; }
  .arena-crowd.safe { background: rgba(22, 163, 74, 0.14); color: #15803d; }
  .arena-crowd.mid { background: rgba(217, 119, 6, 0.16); color: #b45309; }
  .arena-crowd.hot { background: rgba(225, 29, 72, 0.14); color: #be123c; }
  html[data-theme-mode="dark"] .arena-crowd.safe { color: #4ade80; }
  html[data-theme-mode="dark"] .arena-crowd.mid { color: #fbbf24; }
  html[data-theme-mode="dark"] .arena-crowd.hot { color: #fb7185; }
  .arena-roster { display: flex; flex-direction: column; gap: 8px; }
  .arena-p-row {
    display: grid; grid-template-columns: minmax(0, 1.4fr) auto minmax(90px, 0.9fr); gap: 10px; align-items: center;
    padding: 9px 11px; border-radius: 13px;
    background: color-mix(in srgb, var(--surface-low) 46%, transparent);
    border: 1px solid var(--glass-border); min-width: 0;
  }
  .arena-p-row.is-me { border-color: var(--primary-border); background: var(--liquid-sheen), var(--primary-soft); }
  .arena-who { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .arena-ava { width: 30px; height: 30px; border-radius: 999px; flex-shrink: 0; object-fit: cover; display: grid; place-items: center; font-size: 0.78rem; font-weight: 700; color: var(--primary-ink); background: var(--primary-soft); border: 1px solid var(--primary-border); }
  .arena-name-col { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
  .arena-name-line { display: flex; align-items: center; gap: 5px; min-width: 0; flex-wrap: wrap; }
  .arena-name { font-size: 0.83rem; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 150px; }
  .arena-me-tag { font-size: 0.64rem; font-weight: 700; padding: 0 5px; border-radius: 999px; background: var(--primary); color: #fff; line-height: 1.5; }
  .arena-title-pill { font-size: 0.66rem; font-weight: 700; padding: 1px 6px; border-radius: 999px; white-space: nowrap; line-height: 1.45; }
  .arena-title-pill.lucky { background: linear-gradient(135deg, rgba(245, 158, 11, 0.22), rgba(20, 184, 166, 0.2)); color: #b45309; border: 1px solid rgba(245, 158, 11, 0.36); }
  .arena-title-pill.unlucky { background: linear-gradient(135deg, rgba(139, 92, 246, 0.2), rgba(217, 119, 6, 0.16)); color: #6d28d9; border: 1px solid rgba(139, 92, 246, 0.34); }
  .arena-title-pill.neutral { background: color-mix(in srgb, var(--surface-high) 60%, transparent); color: var(--muted); border: 1px solid var(--glass-border); }
  html[data-theme-mode="dark"] .arena-title-pill.lucky { color: #fcd34d; }
  html[data-theme-mode="dark"] .arena-title-pill.unlucky { color: #c4b5fd; }
  .arena-quota-txt { font-size: 0.78rem; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .arena-bar-cell { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .arena-bar { flex: 1; height: 7px; border-radius: 999px; background: color-mix(in srgb, var(--text) 10%, transparent); overflow: hidden; min-width: 44px; }
  .arena-bar > i { display: block; height: 100%; border-radius: 999px; background: var(--primary); transition: width .35s ease; }
  .arena-pct { font-size: 0.78rem; font-weight: 700; font-variant-numeric: tabular-nums; min-width: 44px; text-align: right; color: var(--text); }
  .arena-feed { display: flex; flex-direction: column; gap: 6px; max-height: 260px; overflow-y: auto; }
  .arena-feed-row { display: flex; align-items: center; gap: 8px; font-size: 0.78rem; padding: 6px 8px; border-radius: 10px; background: color-mix(in srgb, var(--surface-low) 42%, transparent); flex-wrap: wrap; }
  .arena-feed-ts { font-size: 0.72rem; color: var(--muted); font-variant-numeric: tabular-nums; flex-shrink: 0; }
  .arena-settle-list { display: flex; flex-direction: column; gap: 7px; }
  .arena-settle-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px; border-radius: 12px; background: color-mix(in srgb, var(--surface-low) 46%, transparent); border: 1px solid var(--glass-border); flex-wrap: wrap; }
  .arena-res-pill { font-size: 0.7rem; font-weight: 700; padding: 2px 7px; border-radius: 999px; white-space: nowrap; }
  .arena-res-pill.won { background: rgba(22, 163, 74, 0.14); color: #15803d; }
  .arena-res-pill.lost { background: color-mix(in srgb, var(--text) 8%, transparent); color: var(--muted); }
  .arena-res-pill.god { background: rgba(245, 158, 11, 0.2); color: #b45309; border: 1px solid rgba(245, 158, 11, 0.35); }
  .arena-res-pill.flip { background: rgba(225, 29, 72, 0.14); color: #be123c; border: 1px solid rgba(225, 29, 72, 0.3); }
  html[data-theme-mode="dark"] .arena-res-pill.won { color: #4ade80; }
  html[data-theme-mode="dark"] .arena-res-pill.god { color: #fcd34d; }
  html[data-theme-mode="dark"] .arena-res-pill.flip { color: #fb7185; }
  .arena-boards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .arena-lb-list { display: flex; flex-direction: column; gap: 7px; }
  .arena-lb-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px; border-radius: 12px; background: color-mix(in srgb, var(--surface-low) 46%, transparent); border: 1px solid var(--glass-border); min-width: 0; }
  .arena-rank { width: 22px; height: 22px; border-radius: 999px; flex-shrink: 0; display: grid; place-items: center; font-size: 0.72rem; font-weight: 800; color: var(--muted); background: color-mix(in srgb, var(--text) 8%, transparent); font-variant-numeric: tabular-nums; }
  .arena-rank.top { background: var(--primary-soft); color: var(--primary-ink); border: 1px solid var(--primary-border); }
  .arena-rank svg { width: 13px; height: 13px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
  .arena-lb-stat { font-size: 0.73rem; color: var(--muted); white-space: nowrap; font-variant-numeric: tabular-nums; text-align: right; }
  .arena-join-grid { display: flex; flex-direction: column; gap: 10px; }
  @media (max-width: 768px) {
    .arena-card { padding: 13px; border-radius: 18px; }
    .arena-hero { grid-template-columns: minmax(0, 1fr); }
    .arena-boards { grid-template-columns: minmax(0, 1fr); }
    .arena-pools { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
    .arena-p-row { grid-template-columns: minmax(0, 1fr) auto; gap: 6px 8px; }
    .arena-bar-cell { grid-column: 1 / -1; }
    .arena-sim-btns { width: 100%; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .arena-sim-btns .btn { width: 100%; justify-content: center; }
    .arena-name { max-width: 120px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .arena-prob-big.pulse-up, .arena-prob-big.pulse-down { animation: none; }
    .arena-bar > i { transition: none; }
  }
</style>
</head>
<body>

<!-- ==================== 0. 门禁握手过渡态 ==================== -->
<div id="bootView" class="gate-shell">
  <div class="gate-theme-float">__THEME_SWITCHER_HTML____ACCENT_PICKER_HTML__</div>
  <div class="boot-box">
    <div class="boot-cat-pad" aria-hidden="true">
      <span class="cat-img boot-cat-img"></span>
    </div>
    <div class="boot-text">正在推开小锅饭大门…</div>
    <div class="boot-bar" aria-hidden="true"></div>
  </div>
</div>

<!-- ==================== 1. 未登录全屏大门（HTTP 401 原地渲染） ==================== -->
<div id="gateView" class="gate-shell hidden">
  <div class="gate-theme-float">__THEME_SWITCHER_HTML____ACCENT_PICKER_HTML__</div>
  <main class="gate-card" aria-labelledby="gateTitle">
    <div class="gate-hero">
      <div class="gate-cat-pad" aria-hidden="true">
        <span class="cat-img gate-cat-img"></span>
      </div>
      <div class="gate-title-row">
        <h1 class="gate-title" id="gateTitle">雲妈小锅饭</h1>
      </div>
    </div>

    <div id="gateMaintenanceBox" class="maint-banner hidden" role="status">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>
      <div class="maint-banner-body">
        <div class="maint-banner-title"><span>技术性闭站维护中</span><span class="badge b-warn">维护</span></div>
        <div class="maint-banner-msg" id="gateMaintenanceMsg"></div>
      </div>
    </div>

    <div id="gateAlert" class="notice notice-err hidden" role="alert"></div>

    <div class="gate-rules">
      <div class="gate-rule">
        <span class="gate-rule-ic" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg></span>
        <span>仅限 <b id="gateGuildName">类脑ΟΔΥΣΣΕΙΑ</b> 在群且通过筛查的成员进入，防脚本与非社区滥用。</span>
      </div>
      <div class="gate-rule">
        <span class="gate-rule-ic" aria-hidden="true"><svg viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg></span>
        <span>仅核验成员身份组，不读取私信与对话内容，全程隐私隔离。</span>
      </div>
      <div class="gate-rule">
        <span class="gate-rule-ic" aria-hidden="true"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg></span>
        <span id="gateCycleRule">饭票按周期一键续期，续期不改变你的 API Key，无需重配酒馆。</span>
      </div>
    </div>

    <a class="btn btn-primary gate-cta" id="gateLoginBtn" href="/auth/discord/login?return_to=/portal">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.317 4.37a19.79 19.79 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.864-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.74 19.74 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.057a.082.082 0 0 0 .031.057 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028c.462-.63.874-1.295 1.226-1.994.021-.041.001-.09-.041-.106a13.11 13.11 0 0 1-1.872-.892.077.077 0 0 1-.008-.128 10.2 10.2 0 0 0 .372-.292.074.074 0 0 1 .077-.01c3.928 1.793 8.18 1.793 12.062 0a.074.074 0 0 1 .078.01c.12.098.246.198.373.292a.077.077 0 0 1-.006.127 12.3 12.3 0 0 1-1.873.892.077.077 0 0 0-.041.107c.36.698.772 1.362 1.225 1.993a.076.076 0 0 0 .084.028 19.84 19.84 0 0 0 6.002-3.03.077.077 0 0 0 .032-.054c.5-5.177-.838-9.674-3.549-13.66a.061.061 0 0 0-.031-.028zM8.02 15.33c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.956 2.418-2.157 2.418zm7.975 0c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.946 2.418-2.157 2.418z"/></svg>
      <span>用 Discord 验证类脑身份进入</span>
    </a>

    <div class="gate-foot">
      <span id="gateFootHint">通过 OAuth2 安全授权进入</span>
    </div>
  </main>
</div>

<!-- ==================== 2. 已登录正式门户（HTTP 200 · 4 页面 App Shell） ==================== -->
<div id="portalView" class="portal-shell hidden">
  <!-- 移动端顶部栏 -->
  <div class="p-mob-top">
    <div class="p-mob-brand">
      __BRAND_CAT_HTML__
      <b id="siteTitleMob" class="p-mob-title">雲妈小锅饭</b>
    </div>
    <div class="p-mob-actions" id="appearWrap">
      <button type="button" class="p-appear-btn" id="appearBtn" aria-haspopup="dialog" aria-expanded="false" aria-controls="appearPop" title="外观设置" onclick="toggleAppearPop()"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.8-.8 1.8-1.7 0-.5-.2-.9-.5-1.2-.3-.3-.5-.7-.5-1.2 0-.9.8-1.7 1.7-1.7H16a5 5 0 0 0 5-5c0-4-4-7.2-9-7.2z"/><circle cx="7.5" cy="11.5" r="1.1"/><circle cx="10" cy="7.5" r="1.1"/><circle cx="14.5" cy="7.5" r="1.1"/></svg><span>外观</span></button>
      <button class="btn btn-ghost btn-sm p-mob-logout" type="button" onclick="logoutPortal()">退出</button>
      <div class="p-appear-pop hidden" id="appearPop" role="dialog" aria-label="外观设置">
        <div class="p-appear-lbl">显示模式</div>
        __THEME_SWITCHER_HTML__
        <div class="p-appear-lbl">主题色</div>
        __ACCENT_PICKER_HTML__
      </div>
    </div>
  </div>

  <!-- 移动端五格胶囊导航 -->
  <div class="p-mob-nav" role="tablist" aria-label="门户导航">
    <button type="button" class="p-nav-btn active" data-ppage="lottery" aria-label="开锅摇号" onclick="switchPortalPage('lottery')">
      <span class="p-nav-label">摇号</span>
    </button>
    <button type="button" class="p-nav-btn" data-ppage="arena" aria-label="博弈台" onclick="switchPortalPage('arena')">
      <span class="p-nav-label">博弈</span>
    </button>
    <button type="button" class="p-nav-btn" data-ppage="ticket" aria-label="我的饭票" onclick="switchPortalPage('ticket')">
      <span class="p-nav-label">饭票</span>
    </button>
    <button type="button" class="p-nav-btn" data-ppage="connect" aria-label="酒馆接入" onclick="switchPortalPage('connect')">
      <span class="p-nav-label">接入</span>
    </button>
    <button type="button" class="p-nav-btn" data-ppage="profile" aria-label="个人中心 · 调用记录 / 信誉与申诉" onclick="switchPortalPage('profile')">
      <span class="p-nav-label">个人</span>
    </button>
  </div>

  <!-- 桌面端左侧导航栏 -->
  <nav class="p-side" aria-label="门户导航">
    <div class="p-side-brand">
      __BRAND_CAT_HTML__
      <div style="min-width:0;max-width:100%;">
        <div class="p-side-brand-row">
          <h1 id="siteTitle">雲妈小锅饭</h1>
          <span class="dot-st dot-ok" id="serviceDot" style="font-size:0.72rem;">运行中</span>
        </div>
        <div class="muted tnum" style="font-size:0.72rem;margin-top:2px;" id="resetCountdown">北京时间 16:00 刷新 · 计算中...</div>
      </div>
    </div>

    <div class="p-nav-list">
      <button type="button" class="p-nav-btn active" data-ppage="lottery" aria-label="开锅摇号" onclick="switchPortalPage('lottery')">
        <span class="p-nav-label">摇号</span>
      </button>
      <button type="button" class="p-nav-btn" data-ppage="arena" aria-label="博弈台" onclick="switchPortalPage('arena')">
        <span class="p-nav-label">博弈</span>
      </button>
      <button type="button" class="p-nav-btn" data-ppage="ticket" aria-label="我的饭票" onclick="switchPortalPage('ticket')">
        <span class="p-nav-label">饭票</span>
        <span id="navBadgeTicket"></span>
      </button>
      <button type="button" class="p-nav-btn" data-ppage="connect" aria-label="酒馆接入" onclick="switchPortalPage('connect')">
        <span class="p-nav-label">接入</span>
      </button>
      <button type="button" class="p-nav-btn" data-ppage="profile" aria-label="个人中心 · 调用记录 / 信誉与申诉" onclick="switchPortalPage('profile')">
        <span class="p-nav-label">个人</span>
        <span id="navBadgeRep"></span>
      </button>
    </div>

    <div class="p-side-foot">
      <div id="headerActions" style="display:flex;align-items:center;justify-content:center;gap:6px;flex-wrap:wrap;"></div>
      <div class="p-side-appear">
        __THEME_SWITCHER_HTML__
        __ACCENT_PICKER_HTML__
      </div>
      <div class="p-side-legal">
        <a href="/terms" target="_blank" rel="noopener">服务条款</a>
        <span aria-hidden="true">·</span>
        <a href="/privacy" target="_blank" rel="noopener">隐私政策</a>
      </div>
    </div>
  </nav>

  <!-- 右侧宽屏主舞台 -->
  <main class="p-main">
    <div class="p-stage">
      <div id="portalAlert" class="notice notice-err hidden"></div>

      <!-- ==================== 页面 1：开锅摇号 (#lottery) ==================== -->
      <section id="p-page-lottery" class="p-page active">
        <div id="portalMaintenanceBox" class="maint-banner hidden" role="status">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>
          <div class="maint-banner-body">
            <div class="maint-banner-title"><span>技术性闭站维护中</span><span class="badge b-warn">暂不扣罚未用饭票</span></div>
            <div class="maint-banner-msg" id="portalMaintenanceMsg"></div>
          </div>
        </div>
        <div id="announcementBox" class="notice notice-info hidden"></div>
        <div id="expiredQuickBanner" class="notice notice-err hidden" style="justify-content:space-between;align-items:center;flex-wrap:wrap;">
          <span>饭票已到期暂停调用，一键续期即可立刻恢复酒馆使用（不改 API Key）。</span>
          <button class="btn btn-primary btn-sm" type="button" onclick="activateMealTicket()">立即续期</button>
        </div>

        <div id="lotterySection" class="hidden">
          <div class="p-page-head">
            <h2>开锅摇号大厅</h2>
            <span class="muted tnum" style="font-size:0.79rem;" id="lotPtDateLabel">每 6 秒自动同步热度</span>
          </div>

          <div class="lot-timeline" id="lotTimeline"></div>
          <div class="lot-banner" id="lotWindowBanner">
            <div class="lot-cd-title" id="lotBannerTitle">正在同步摇号窗口…</div>
            <div class="lot-cd-clock" id="lotBannerClock">--:--</div>
            <div class="muted" style="font-size:0.79rem;" id="lotBannerSub">上一锅未抽完余量将自动合并至下一锅</div>
            <div class="lot-meta-row" id="lotBannerMeta"></div>
          </div>

          <div class="sec-head">
            <span class="sec-title">标准 pg-* 模型池实时热度 · 点击卡片弹出申报台</span>
            <span class="muted" style="font-size:0.78rem;">申请越少，中签权重越高</span>
          </div>
          <div class="notice notice-info" style="margin-bottom:10px; font-size:0.8rem;">
            <span>中签后刷新 <code class="inline">/v1/models</code> 选用对应 <code class="inline">pg-*</code> 模型；思考强度在客户端切换（仍兼容手填 <code class="inline">-minimal ~ -xhigh</code> 后缀，共用中签次数）。</span>
          </div>
          <div class="lot-pool-grid" id="lotPoolsGrid"></div>
        </div>

        <!-- 兼容回退：关闭抽签模式时展示常规每日额度 -->
        <div id="myQuotaSection">
          <div class="sec-head">
            <span class="sec-title">我的今日额度</span>
            <span class="muted tnum" style="font-size:0.78rem;" id="myQuotaSummary">仅 HTTP 200 成功响应计次</span>
          </div>
          <div class="grid-cards" id="myQuotaGrid"></div>
        </div>
      </section>

      <!-- ==================== 页面 1.5：博弈 (#arena) ==================== -->
      <section id="p-page-arena" class="p-page">
        <div id="arenaRoot">
          <div class="card"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">博弈台筹备中</div><div class="empty-sub">报名摇号后可在这里查看对局。</div></div></div>
        </div>
      </section>

      <!-- ==================== 页面 2：我的饭票 (#ticket) ==================== -->
      <section id="p-page-ticket" class="p-page">
        <div class="p-page-head">
          <h2>我的饭票</h2>
          <span class="muted tnum" style="font-size:0.79rem;" id="ticketResetHint">北京时间 16:00 刷新</span>
        </div>

        <div id="lotBowlCard" class="bowl-card"></div>

        <!-- 门户 7 天饭票周期续期卡 -->
        <section id="activationCard" class="ticket-card hidden" aria-live="polite">
          <div class="ticket-main">
            <div class="ticket-top">
              <span class="ticket-title" id="ticketTitle">饭票有效中</span>
              <span class="badge b-primary tnum" id="ticketBadge">剩余计算中</span>
            </div>
            <div class="ticket-countdown tnum" id="ticketCountdown">--</div>
            <div class="ticket-note" id="ticketNote">续期不会改变你的 API Key，无需修改酒馆配置。</div>
          </div>
          <div class="ticket-actions">
            <button class="btn btn-primary" type="button" id="activateBtn" onclick="activateMealTicket()">一键续期饭票</button>
          </div>
        </section>

        <!-- 今日摇号开奖记录与公平验签 -->
        <div id="lotHistoryWrap">
          <div class="sec-head">
            <span class="sec-title">今日摇号记录与公平验签</span>
            <span class="muted" style="font-size:0.78rem;">SHA-256 封印 → 公开种子</span>
          </div>
          <div class="card" id="lotHistoryList" style="padding:14px 16px;"></div>
          <div class="card" id="lotSeedsList" style="padding:14px 16px;"></div>
        </div>
      </section>

      <!-- ==================== 页面 3：酒馆接入 (#connect) ==================== -->
      <section id="p-page-connect" class="p-page">
        <div class="p-page-head">
          <h2>酒馆接入</h2>
          <span class="muted" style="font-size:0.79rem;">SillyTavern · OpenAI 兼容</span>
        </div>

        <section class="card">
          <div class="endpoint-hero">
            <div class="ep-top-row">
              <div class="ep-label">
                <svg viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
                <span>Base URL</span>
              </div>
              <button class="btn btn-tonal btn-sm" type="button" onclick="copyText(document.getElementById('oaiBaseUrl').textContent, '已复制 OpenAI Base URL')">复制地址</button>
            </div>
            <div class="endpoint-click" onclick="copyText(document.getElementById('oaiBaseUrl').textContent, '已复制 OpenAI 兼容接口地址')" title="点击复制接口地址">
              <div class="ep-url mono tnum" id="heroEndpointDisplay">--</div>
            </div>
            <span id="oaiBaseUrl" class="hidden"></span>
            <span id="gemBaseUrl" class="hidden"></span>
          </div>

          <hr class="g-div" />

          <div id="userCard">
            <div class="kv-row" style="margin-bottom:8px;">
              <div>
                <div style="font-weight:600; font-size:0.92rem; display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                  <span>API Key</span>
                  <span class="tip" tabindex="0" data-tip="勿外传 Key，疑似泄露请立即重置">?</span>
                  <span class="badge b-ok hidden" id="lifetimeTicketBadge">长期有效</span>
                </div>
                <div class="muted tnum" id="userMeta"></div>
              </div>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                <button class="btn btn-ghost btn-sm" type="button" onclick="toggleKeyMask()">显示 / 隐藏</button>
                <button class="btn btn-tonal btn-sm" type="button" onclick="copyText(STATE.rawKey, '已复制个人 API Key')">复制 Key</button>
                <button class="btn btn-danger btn-sm" type="button" onclick="rotateKey()">重置 Key</button>
              </div>
            </div>
            <div class="code-bar mono">
              <span class="code-txt" id="myKeyDisplay">sk-••••••••</span>
              <span class="badge b-primary">隐私隔离</span>
            </div>
          </div>

          <hr class="g-div" />

          <div class="metric-split">
            <div class="metric-col">
              <div class="metric-lbl">可用模型数</div>
              <div class="metric-val" id="heroBucketMetric">-- / --</div>
            </div>
            <div class="v-div"></div>
            <div class="metric-col">
              <div class="metric-lbl">号池平均余量</div>
              <div class="metric-val" style="color:var(--primary-ink);" id="heroPoolPct">--%</div>
            </div>
            <div class="v-div"></div>
            <div class="metric-col">
              <div class="metric-lbl">本周期重置倒计时</div>
              <div class="metric-val" id="heroCountdown">--:--:--</div>
            </div>
          </div>
        </section>
      </section>


      <!-- ==================== 页面 5：个人中心 (#profile) ==================== -->
      <section id="p-page-profile" class="p-page">
        <div class="card prof-card">
          <div class="prof-main">
            <span class="prof-avatar" id="profAvatar">?</span>
            <div class="prof-meta">
              <div class="prof-name-row">
                <b class="prof-name" id="profName">社区成员</b>
                <span class="badge b-primary" id="profTierBadge">--</span>
                <span class="badge b-ultra hidden" id="profTitleBadge"></span>
              </div>
              <div class="prof-sub tnum" id="profRepSummary">信誉倍率 ×1.00 · 连黑保底 0 锅</div>
            </div>
          </div>
        </div>

        <div class="seg-ctrl prof-seg" role="tablist" aria-label="个人中心">
          <button type="button" class="active" id="profSegRecords" data-ppage="records" role="tab" aria-selected="true" onclick="setProfileView('calls')">调用记录</button>
          <button type="button" id="profSegLotlog" role="tab" aria-selected="false" onclick="setProfileView('lotlog')">摇号流水</button>
          <button type="button" id="profSegRep" role="tab" aria-selected="false" onclick="setProfileView('reputation')">信誉申诉</button>
        </div>

      <!-- 个人 · 调用记录 / 摇号流水 -->
      <section id="p-page-records" class="prof-view" aria-label="调用记录">
        <div class="p-page-head prof-rec-head">
          <div class="rec-head-actions">
            <div class="rec-seg hidden" id="recTabSeg" role="tablist" aria-label="记录类型">
              <button type="button" class="active" data-rtab="calls" role="tab" aria-selected="true" onclick="switchRecTab('calls')">调用记录</button>
              <button type="button" data-rtab="lottery" role="tab" aria-selected="false" onclick="switchRecTab('lottery')">摇号流水</button>
            </div>
            <button class="btn btn-ghost btn-sm" type="button" id="recRefreshBtn" onclick="loadRecords()">刷新</button>
          </div>
        </div>
        <div id="recNotice" class="notice notice-info hidden"></div>

        <div id="recCallsPane">
          <div class="card rec-filter-card">
            <div class="rec-search">
              <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
              <input id="recSearch" type="text" placeholder="搜索模型、模型池、协议、状态码或报错信息" autocomplete="off" oninput="onRecSearchInput(this.value)" />
              <button type="button" class="rec-search-clear hidden" id="recSearchClear" onclick="clearRecSearch()" aria-label="清除搜索">&times;</button>
            </div>
            <div class="rec-seg rec-seg-full" id="recStatusSeg" role="tablist" aria-label="状态筛选"></div>
            <div class="rec-filter-row"><span class="rec-filter-lbl">时间</span><div class="rec-pills" id="recRangePills"></div></div>
            <div class="rec-filter-row hidden" id="recModelRow"><span class="rec-filter-lbl">模型</span><div class="rec-pills" id="recModelPills"></div></div>
            <div class="rec-active" id="recActiveChips"></div>
          </div>
          <div class="rec-stats" id="recStats"></div>
          <div id="recList"><div class="rec-loading">正在加载调用记录...</div></div>
          <div class="rec-more hidden" id="recMoreWrap">
            <button class="btn btn-ghost btn-sm" type="button" onclick="loadMoreRecords()">加载更多</button>
          </div>
        </div>

        <div id="recLotteryPane" class="hidden">
          <div id="recLotList"><div class="rec-loading">正在加载摇号流水...</div></div>
        </div>
      </section>

      <!-- 个人 · 信誉申诉 -->
      <section id="p-page-reputation" class="prof-view hidden" aria-label="信誉与申诉">
        <div class="prof-view-note muted">信誉与申诉 · 公开透明的防浪费与保底机制</div>

        <div class="rep-kpi-grid" id="repKpiGrid"></div>

        <div class="rep-rules-grid">
          <div class="rep-rule-tile">
            <b><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M11 20A7 7 0 0 1 9.8 6.1C15.5 5 17 4.5 19 2c1 2 2 4.2 2 8 0 5.5-4.8 10-10 10Z"/><path d="M2 21c0-3 1.9-5.4 5.2-6"/></svg>良性履约自动消层</b>
            <span>日结浪费度 &le; 40% 且正常对话履约，系统自动逐步消除历史惩罚层数。</span>
          </div>
          <div class="rep-rule-tile">
            <b><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></svg>提前退回免计浪费</b>
            <span>下一锅开窗前退回剩余额度，并入下锅且免计浪费度。</span>
          </div>
          <div class="rep-rule-tile">
            <b><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>满 3 层冻结可随时申诉</b>
            <span>若因临时断网、误判或特殊原因触发 DEBUFF 或冻结，可在此提交申诉由管理员复核减免。</span>
          </div>
        </div>

        <div id="lotAppealCard" class="appeal-card"></div>
      </section>
      </section>
    </div>
  </main>
</div>

<!-- 弹窗 / 底部抽屉：份额滑块与实时权重申报台 -->
<div class="p-modal-bg" id="lotApplyModal" onclick="if(event.target===this)closeApplyModal()">
  <div class="p-modal">
    <div id="lotApplyBox"></div>
  </div>
</div>

<div class="toast" id="toast"></div>
<div id="zyTipBox" role="tooltip"></div>

<script>
__THEME_WIDGET_JS__
window.zySetAccent = window.zySetAccent || window.setEggAccent;
window.zySetTheme = window.zySetTheme || window.setEggTheme;
function toggleAppearPop(force) {
  const pop = document.getElementById('appearPop');
  const btn = document.getElementById('appearBtn');
  if (!pop || !btn) return;
  const open = typeof force === 'boolean' ? force : pop.classList.contains('hidden');
  pop.classList.toggle('hidden', !open);
  btn.classList.toggle('active', open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}
document.addEventListener('click', e => {
  const wrap = document.getElementById('appearWrap');
  if (wrap && !wrap.contains(e.target)) toggleAppearPop(false);
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') toggleAppearPop(false); });

const STATE = {
  rawKey: '',
  maskedKey: '',
  showKey: false,
  resetSec: 0,
  activation: null,
  baseOrigin: window.location.origin,
  lastGate: null,
  lottery: null,
  selectedBucketId: '',
  selectedQuota: 10,
  lotPollTimer: null,
  lotWindowRemSec: 0,
  lotNextOpenSec: 0,
  appealDraft: '',
};

const REASON_MESSAGES = {
  discord_not_configured: '管理员尚未配置 Discord OAuth2 登录，请稍后再试。',
  oauth_cancelled: '你取消了 Discord 授权，如需进入请重新点击登录。',
  invalid_oauth_state: '授权会话已过期或重复提交，请重新点击登录。',
  rate_limited: '登录请求过于频繁，请稍后再试。',
  discord_token_exchange_failed: '与 Discord 交换令牌失败，请稍后重试。',
  discord_api_error: 'Discord 接口暂时不可用，请稍后重试。',
  not_in_guild: '尚未加入目标社区服务器，请先加群后再点击登录验证。',
  guild_pending: '尚未完成社区服务器入群规则筛查（Membership Screening）。',
  guild_muted: '你的账号当前在社区服务器内处于禁言处罚期，暂无法进入。',
  role_required: '尚未获得指定的社区验证身份组，拿到身份组后重新登录即可。',
  role_blocked: '你的账号持有受限身份组，暂无法使用本站服务。',
  account_banned: '你的账号已被管理员限制使用。',
  guild_revoked: '社区身份复核未通过，重新合规后再次点击 Discord 登录即可恢复。',
};

const WARN_REASONS = new Set([
  'guild_revoked', 'role_required', 'role_blocked', 'not_in_guild',
  'guild_pending', 'guild_muted', 'oauth_cancelled', 'invalid_oauth_state', 'rate_limited',
]);

function escHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove('show'), 2600);
}

async function copyText(txt, msg) {
  if (!txt) return showToast('暂无可复制内容');
  try { await navigator.clipboard.writeText(txt); showToast(msg || '已复制'); }
  catch { showToast('复制失败，请手动选中复制'); }
}

function fmtCountdown(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = String(Math.floor(sec / 3600)).padStart(2, '0');
  const m = String(Math.floor((sec % 3600) / 60)).padStart(2, '0');
  const s = String(sec % 60).padStart(2, '0');
  return `${h}:${m}:${s}`;
}

function fmtDurationDHM(sec) {
  sec = Math.max(0, Math.floor(sec));
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return `${d} 天 ${h} 小时 ${m} 分钟`;
  if (h > 0) return `${h} 小时 ${m} 分钟`;
  if (m > 0) return `${m} 分钟`;
  return `${sec} 秒`;
}

const BJT_TZ = 'Asia/Shanghai';
function bjtParts(date) {
  const out = {};
  try {
    new Intl.DateTimeFormat('en-CA', {
      timeZone: BJT_TZ, year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    }).formatToParts(date).forEach(p => { out[p.type] = p.value; });
  } catch {}
  if (out.hour === '24') out.hour = '00';
  return out;
}
function bjtToDate(tsOrIso) {
  if (tsOrIso instanceof Date) return tsOrIso;
  if (typeof tsOrIso === 'number' || /^\d+(\.\d+)?$/.test(String(tsOrIso || ''))) {
    let n = Number(tsOrIso);
    if (n < 1e12) n *= 1000;
    return new Date(n);
  }
  return new Date(tsOrIso);
}
function fmtBjtDate(d) {
  const p = bjtParts(bjtToDate(d || new Date()));
  return p.year ? `${p.year}-${p.month}-${p.day}` : '';
}
function fmtBjtDateTime(tsOrIso) {
  if (!tsOrIso) return '';
  const date = bjtToDate(tsOrIso);
  if (isNaN(date.getTime())) return '';
  const p = bjtParts(date);
  return p.year ? `${p.month}-${p.day} ${p.hour}:${p.minute}` : '';
}
function getBjtResetHm(src) {
  if (src && typeof src.reset_bjt_hm === 'string' && /^\d{1,2}:\d{2}$/.test(src.reset_bjt_hm)) return src.reset_bjt_hm;
  const sec = Number((src && src.seconds_until_reset) ?? 0);
  if (sec > 0) {
    try {
      const hm = new Intl.DateTimeFormat('zh-CN', { timeZone: BJT_TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
        .format(new Date(Date.now() + sec * 1000)).replace(/^24:/, '00:');
      if (/^\d{2}:\d{2}$/.test(hm)) {
        // round to the nearest quarter hour so drifting countdowns don't show odd minutes
        const [h, m] = hm.split(':').map(Number);
        const total = (h * 60 + Math.round(m / 15) * 15) % 1440;
        return String(Math.floor(total / 60)).padStart(2, '0') + ':' + String(total % 60).padStart(2, '0');
      }
    } catch {}
  }
  return (typeof STATE !== 'undefined' && STATE.resetHm) || '16:00';
}
function syncResetHmLabels() {
  const hm = STATE.resetHm || '16:00';
  const t = document.getElementById('ticketResetHint');
  if (t) t.textContent = `北京时间 ${hm} 刷新`;
}
function fmtLocalTime(ts) {
  return fmtBjtDateTime(ts);
}

function switchView(view) {
  document.getElementById('bootView').classList.toggle('hidden', view !== 'boot');
  document.getElementById('gateView').classList.toggle('hidden', view !== 'gate');
  document.getElementById('portalView').classList.toggle('hidden', view !== 'portal');
}

function renderGateAlert(reason, message) {
  const el = document.getElementById('gateAlert');
  const text = (message || '').trim() || REASON_MESSAGES[reason] || '';
  if (!text) {
    el.classList.add('hidden');
    el.innerHTML = '';
    return;
  }
  const isWarn = WARN_REASONS.has(reason);
  el.className = `notice ${isWarn ? 'notice-warn' : 'notice-err'}`;
  const icon = isWarn
    ? '<svg viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>'
    : '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>';
  el.innerHTML = `${icon}<span>${escHtml(text)}</span>`;
}

function showGateView(gate, reason, message) {
  stopLotteryPoll();
  const g = gate || STATE.lastGate || {};
  STATE.lastGate = g;
  STATE.activation = null;
  STATE.rawKey = '';
  STATE.maskedKey = '';

  const title = g.site_title || '雲妈小锅饭';
  document.getElementById('gateTitle').textContent = title;
  document.title = title;

  const gname = g.discord_guild_name || '类脑ΟΔΥΣΣΕΙΑ';
  document.getElementById('gateGuildName').textContent = gname;

  const cycleDays = Number(g.activation_cycle_days ?? 7);
  document.getElementById('gateCycleRule').textContent = cycleDays > 0
    ? `饭票每 ${cycleDays} 天在门户一键续期一次，续期不改变你的 API Key。`
    : '当前无需定期续期饭票，验证通过即可长期使用。';

  const loginBtn = document.getElementById('gateLoginBtn');
  const loginSpan = loginBtn ? loginBtn.querySelector('span') : null;
  const loginUrl = g.login_url || '/auth/discord/login';
  loginBtn.href = loginUrl.includes('?') ? loginUrl : `${loginUrl}?return_to=/portal`;
  const configured = g.discord_configured !== false;
  const maintClosed = Boolean(g.maintenance_closed);
  const maintMsg = String(g.maintenance_message || '').trim() || '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
  STATE.maintenanceClosed = maintClosed;
  STATE.maintenanceMessage = maintMsg;
  const gMaintBox = document.getElementById('gateMaintenanceBox');
  const gMaintMsg = document.getElementById('gateMaintenanceMsg');
  if (gMaintBox) gMaintBox.classList.toggle('hidden', !maintClosed);
  if (gMaintMsg) gMaintMsg.textContent = maintMsg;
  const canLogin = configured && !maintClosed;
  loginBtn.classList.toggle('disabled', !canLogin);
  loginBtn.setAttribute('aria-disabled', canLogin ? 'false' : 'true');
  if (canLogin) loginBtn.removeAttribute('tabindex');
  else loginBtn.setAttribute('tabindex', '-1');
  if (loginSpan) loginSpan.textContent = maintClosed ? '技术性闭站维护中' : '用 Discord 验证类脑身份进入';
  document.getElementById('gateFootHint').textContent = maintClosed
    ? '维护期间已中签未用额度自动豁免违规审计'
    : (configured ? '通过 OAuth2 安全授权进入' : '等待管理员配置 Discord OAuth2');

  // Only show alert when explicit reason/error comes from URL or non-trivial 401 reason
  if (reason === 'unauthenticated') {
    renderGateAlert('', '');
  } else {
    renderGateAlert(reason || '', message || '');
  }

  switchView('gate');
}

function renderHeroEndpoint(origin) {
  const el = document.getElementById('heroEndpointDisplay');
  const m = String(origin || '').match(/^(https?:\/\/)(.+)$/i);
  if (!m) { el.textContent = origin + '/v1'; return; }
  el.innerHTML = `<span class="ep-proto">${escHtml(m[1])}</span><span>${escHtml(m[2])}</span><span class="ep-path">/v1</span>`;
}

function toggleKeyMask() {
  STATE.showKey = !STATE.showKey;
  document.getElementById('myKeyDisplay').textContent = STATE.showKey ? STATE.rawKey : STATE.maskedKey;
}

function renderActivationCard() {
  const act = STATE.activation;
  const card = document.getElementById('activationCard');
  const lifeBadge = document.getElementById('lifetimeTicketBadge');
  const svcDot = document.getElementById('serviceDot');
  const expBanner = document.getElementById('expiredQuickBanner');

  if (!act || !act.required) {
    card.classList.add('hidden');
    if (expBanner) expBanner.classList.add('hidden');
    lifeBadge.classList.remove('hidden');
    svcDot.className = 'dot-st dot-ok';
    svcDot.textContent = '运行中';
    syncNavBadges();
    return;
  }

  lifeBadge.classList.add('hidden');
  card.classList.remove('hidden');
  const active = Boolean(act.active);
  if (expBanner) expBanner.classList.toggle('hidden', active);
  const rem = Math.max(0, Number(act.remaining_seconds || 0));
  const untilStr = fmtLocalTime(act.activated_until);
  const cycleDays = Number(act.cycle_days || 7);

  card.classList.toggle('expired', !active);
  const titleEl = document.getElementById('ticketTitle');
  const badgeEl = document.getElementById('ticketBadge');
  const cdEl = document.getElementById('ticketCountdown');
  const noteEl = document.getElementById('ticketNote');
  const btnEl = document.getElementById('activateBtn');

  if (active) {
    titleEl.textContent = '饭票有效中';
    badgeEl.className = rem < 86400 ? 'badge b-warn tnum' : 'badge b-primary tnum';
    badgeEl.textContent = rem < 86400 ? '即将到期' : `周期 ${cycleDays} 天`;
    cdEl.textContent = `剩余 ${fmtDurationDHM(rem)}${untilStr ? ` · 至 ${untilStr}` : ''}`;
    noteEl.textContent = '续期会实时复核类脑身份并刷新有效期，不会改变你的 API Key，无需修改酒馆配置。';
    btnEl.textContent = '一键续期饭票';
    svcDot.className = 'dot-st dot-ok';
    svcDot.textContent = '运行中';
  } else {
    titleEl.textContent = '饭票已待续期，当前酒馆调用已暂停';
    badgeEl.className = 'badge b-err tnum';
    badgeEl.textContent = '待续期';
    cdEl.textContent = untilStr ? `已于 ${untilStr} 到期 · 点击右侧按钮立即恢复` : '点击右侧按钮核验身份并激活饭票';
    noteEl.textContent = '续期成功后酒馆立刻恢复调用；不会改变你的 API Key，无需修改酒馆配置。';
    btnEl.textContent = '立即续期恢复';
    svcDot.className = 'dot-st dot-err';
    svcDot.textContent = '待续期';
  }
  syncNavBadges();
}

// ==================== Page 5: 调用记录 (GGGateway Records.kt) ====================
const REC = {
  tab: 'calls', range: 'current_cycle', status: 'all', protocol: '', model: '', q: '',
  limit: 80, loaded: false, loading: false, seq: 0, data: null,
};
const REC_PAGE_SIZE = 80;
const REC_RANGES = [['current_cycle', '本周期'], ['previous_cycle', '上周期'], ['last_24h', '近 24 小时'], ['all', '全部']];
const REC_PROTOS = [['', '不限'], ['openai', 'OpenAI'], ['gemini', 'Gemini']];
const REC_LOT_STATUS = {
  won: ['中签', 'b-ok'], lost: ['未中', 'b-dim'], pending: ['待开奖', 'b-warn'],
  cancelled: ['已取消', 'b-dim'], direct: ['直扣', 'b-info'],
};
let _recSearchTimer = null;

function recNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
function recTrim0(str) { return str.endsWith('.0') ? str.slice(0, -2) : str; }
function recCompact(v) {
  const n = recNum(v);
  if (Math.abs(n) >= 1e9) return recTrim0((n / 1e9).toFixed(1)) + 'B';
  if (Math.abs(n) >= 1e6) return recTrim0((n / 1e6).toFixed(1)) + 'M';
  if (Math.abs(n) >= 1e3) return recTrim0((n / 1e3).toFixed(1)) + 'K';
  return String(Math.round(n));
}
function recDurParts(ms) {
  const n = recNum(ms);
  if (n >= 1000) return [(n / 1000).toFixed(2), 's'];
  return [String(Math.round(n)), 'ms'];
}
function recDateKey(d) {
  return fmtBjtDate(d);
}
function recDayLabel(key) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(key)) return key;
  const now = new Date();
  if (key === recDateKey(now)) return '今天';
  if (key === recDateKey(new Date(now.getTime() - 86400000))) return '昨天';
  return key.slice(5);
}
function recClock(ts) {
  const n = recNum(ts);
  if (!n) return '--:--:--';
  const p = bjtParts(new Date(n * 1000));
  return p.hour ? `${p.hour}:${p.minute}:${p.second}` : '--:--:--';
}
function recGroupByDay(items, tsOf) {
  const groups = [];
  const map = new Map();
  items.forEach(it => {
    const ts = recNum(tsOf(it));
    const key = ts ? recDateKey(new Date(ts * 1000)) : String(it.bjt_date || it.pt_date || '未知日期');
    if (!map.has(key)) { const g = { key, items: [] }; map.set(key, g); groups.push(g); }
    map.get(key).items.push(it);
  });
  return groups;
}

function recNormalize(d) {
  d = (d && typeof d === 'object') ? d : {};
  const records = Array.isArray(d.records) ? d.records : [];
  const c = d.counts || {};
  const okN = records.filter(r => r && r.ok).length;
  const st = d.stats || {};
  const total = st.total_calls != null ? recNum(st.total_calls) : records.length;
  const succ = st.success_calls != null ? recNum(st.success_calls) : okN;
  const fail = st.failure_calls != null ? recNum(st.failure_calls) : Math.max(0, total - succ);
  const durs = records.map(r => recNum(r.duration_ms)).filter(x => x > 0);
  const tpss = records.map(r => recNum(r.tps)).filter(x => x > 0);
  const sum = (arr, k) => arr.reduce((a, r) => a + recNum(r[k]), 0);
  const pIn = st.prompt_tokens != null ? recNum(st.prompt_tokens) : sum(records, 'prompt_tokens');
  const pOut = st.completion_tokens != null ? recNum(st.completion_tokens) : sum(records, 'completion_tokens');
  return {
    pt_date: d.pt_date || '',
    counts: {
      all: c.all != null ? recNum(c.all) : total,
      success: c.success != null ? recNum(c.success) : succ,
      failure: c.failure != null ? recNum(c.failure) : fail,
    },
    stats: {
      total_calls: total, success_calls: succ, failure_calls: fail,
      success_rate_pct: st.success_rate_pct != null ? recNum(st.success_rate_pct) : (total ? (succ / total) * 100 : 0),
      avg_duration_ms: st.avg_duration_ms != null ? recNum(st.avg_duration_ms) : (durs.length ? durs.reduce((a, b) => a + b, 0) / durs.length : 0),
      avg_tps: st.avg_tps != null ? recNum(st.avg_tps) : (tpss.length ? tpss.reduce((a, b) => a + b, 0) / tpss.length : 0),
      prompt_tokens: pIn, completion_tokens: pOut,
      total_tokens: st.total_tokens != null ? recNum(st.total_tokens) : pIn + pOut,
      cache_hits: st.cache_hits != null ? recNum(st.cache_hits) : records.filter(r => r && r.is_cache).length,
    },
    models: Array.isArray(d.models) ? d.models.filter(m => m && m.model) : [],
    records,
    lottery_history: Array.isArray(d.lottery_history) ? d.lottery_history : [],
  };
}

async function loadRecords() {
  const seq = ++REC.seq;
  REC.loading = true;
  const btn = document.getElementById('recRefreshBtn');
  if (btn) btn.disabled = true;
  const qs = new URLSearchParams({
    range: REC.range, status: REC.status, protocol: REC.protocol,
    model: REC.model, q: REC.q, limit: String(REC.limit),
  });
  let data = null;
  let note = '';
  try {
    const r = await fetch('/api/portal/records?' + qs.toString(), { cache: 'no-store' });
    if (r.status === 401) note = '登录态已失效，请刷新页面重新登录后查看调用记录。';
    else if (r.status === 404) note = '调用记录服务即将上线，暂时没有可展示的数据。';
    else if (!r.ok) note = `调用记录加载失败（HTTP ${r.status}），请稍后点击刷新重试。`;
    else data = await r.json().catch(() => null);
  } catch (e) {
    note = '网络异常，调用记录加载失败，请稍后重试。';
  }
  if (seq !== REC.seq) return;
  REC.loading = false;
  REC.loaded = true;
  if (btn) btn.disabled = false;
  REC.data = recNormalize(data);
  const nEl = document.getElementById('recNotice');
  if (nEl) { nEl.textContent = note; nEl.classList.toggle('hidden', !note); }
  renderRecords();
}

function switchRecTab(tab) {
  REC.tab = tab === 'lottery' ? 'lottery' : 'calls';
  document.querySelectorAll('#recTabSeg [data-rtab]').forEach(b => {
    const on = b.dataset.rtab === REC.tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  document.getElementById('recCallsPane').classList.toggle('hidden', REC.tab !== 'calls');
  document.getElementById('recLotteryPane').classList.toggle('hidden', REC.tab !== 'lottery');
  if (!REC.loaded && !REC.loading) loadRecords();
}
function onRecSearchInput(v) {
  const clr = document.getElementById('recSearchClear');
  if (clr) clr.classList.toggle('hidden', !v);
  clearTimeout(_recSearchTimer);
  _recSearchTimer = setTimeout(() => {
    REC.q = String(v || '').trim();
    REC.limit = REC_PAGE_SIZE;
    loadRecords();
  }, 250);
}
function clearRecSearch() {
  const inp = document.getElementById('recSearch');
  if (inp) inp.value = '';
  const clr = document.getElementById('recSearchClear');
  if (clr) clr.classList.add('hidden');
  clearTimeout(_recSearchTimer);
  REC.q = '';
  REC.limit = REC_PAGE_SIZE;
  loadRecords();
}
function setRecFilter(key, val) {
  if (!['range', 'status', 'protocol', 'model'].includes(key)) return;
  REC[key] = (key === 'model' && REC.model === val) ? '' : val;
  REC.limit = REC_PAGE_SIZE;
  loadRecords();
}
function setRecModelIdx(i) {
  const m = (REC.data && REC.data.models[i]) || null;
  if (m) setRecFilter('model', String(m.model));
}
function clearRecChip(key) {
  if (key === 'q') { clearRecSearch(); return; }
  if (key === 'range') REC.range = 'current_cycle';
  else if (key === 'status') REC.status = 'all';
  else if (key === 'protocol') REC.protocol = '';
  else if (key === 'model') REC.model = '';
  REC.limit = REC_PAGE_SIZE;
  loadRecords();
}
function clearAllRecFilters() {
  REC.range = 'current_cycle'; REC.status = 'all'; REC.protocol = ''; REC.model = '';
  const inp = document.getElementById('recSearch');
  if (inp) inp.value = '';
  const clr = document.getElementById('recSearchClear');
  if (clr) clr.classList.add('hidden');
  clearTimeout(_recSearchTimer);
  REC.q = '';
  REC.limit = REC_PAGE_SIZE;
  loadRecords();
}
function loadMoreRecords() {
  REC.limit += REC_PAGE_SIZE;
  loadRecords();
}

function renderRecFilters() {
  const d = REC.data || recNormalize(null);
  const segEl = document.getElementById('recStatusSeg');
  if (segEl) {
    const opts = [['all', '全部', d.counts.all], ['success', '成功', d.counts.success], ['failure', '失败', d.counts.failure]];
    segEl.innerHTML = opts.map(([k, lbl, n]) =>
      `<button type="button" role="tab" class="${REC.status === k ? 'active' : ''}" aria-selected="${REC.status === k}" onclick="setRecFilter('status','${k}')">${lbl} <span class="cnt tnum">${recNum(n)}</span></button>`
    ).join('');
  }
  const pill = (key, val, label, active) =>
    `<button type="button" class="rec-pill${active ? ' active' : ''}" onclick="setRecFilter('${key}','${val}')">${escHtml(label)}</button>`;
  const rEl = document.getElementById('recRangePills');
  if (rEl) rEl.innerHTML = REC_RANGES.map(([v, l]) => pill('range', v, l, REC.range === v)).join('');
  REC.protocol = '';
  const mRow = document.getElementById('recModelRow');
  const mEl = document.getElementById('recModelPills');
  if (mEl && mRow) {
    mRow.classList.toggle('hidden', !d.models.length);
    mEl.innerHTML = d.models.map((m, i) =>
      `<button type="button" class="rec-pill${REC.model === m.model ? ' active' : ''}" title="${escHtml(m.model)}" onclick="setRecModelIdx(${i})"><span class="mono">${escHtml(m.model)}</span><span class="cnt">(${recNum(m.count)})</span></button>`
    ).join('');
  }
  const chips = [];
  const chip = (key, label) => `<span class="rec-chip"><span>${escHtml(label)}</span><button type="button" aria-label="移除筛选" onclick="clearRecChip('${key}')">&times;</button></span>`;
  if (REC.q) chips.push(chip('q', '搜索：' + REC.q));
  if (REC.status !== 'all') chips.push(chip('status', REC.status === 'success' ? '仅成功' : '仅失败'));
  if (REC.range !== 'current_cycle') chips.push(chip('range', (REC_RANGES.find(x => x[0] === REC.range) || ['', REC.range])[1]));
  if (REC.model) chips.push(chip('model', REC.model));
  const aEl = document.getElementById('recActiveChips');
  if (aEl) aEl.innerHTML = chips.length ? chips.join('') + '<button type="button" class="rec-clear-all" onclick="clearAllRecFilters()">全部清除</button>' : '';
}

function renderRecStats() {
  const el = document.getElementById('recStats');
  if (!el) return;
  const s = (REC.data || recNormalize(null)).stats;
  const [dv, du] = recDurParts(s.avg_duration_ms);
  const tile = (lbl, val, unit, sub) =>
    `<div class="rec-stat"><div class="rec-stat-lbl">${lbl}</div><div class="rec-stat-val">${val}${unit ? `<small>${unit}</small>` : ''}</div><div class="rec-stat-sub">${sub}</div></div>`;
  el.innerHTML = [
    tile('调用', recNum(s.total_calls).toLocaleString(), '次', `成功率 ${recNum(s.success_rate_pct).toFixed(1)}% · 失败 ${recNum(s.failure_calls)}`),
    tile('平均耗时', s.avg_duration_ms ? dv : '--', s.avg_duration_ms ? du : '', `生成均速 ${Math.round(recNum(s.avg_tps))} t/s`),
    tile('输入 Token', recCompact(s.prompt_tokens), '', `缓存命中 ${recNum(s.cache_hits)} 次`),
    tile('输出 Token', recCompact(s.completion_tokens), '', `总计 ${recCompact(s.total_tokens)} Tokens`),
  ].join('');
}

function recStatusBadge(r) {
  const code = recNum(r.status_code);
  if (r.ok) return `<span class="badge b-ok tnum">${code || 200} 成功</span>`;
  if (code === 429) return '<span class="badge b-warn tnum">429 限流</span>';
  return `<span class="badge b-err tnum">${code || 'ERR'} 失败</span>`;
}
function recRowHtml(r) {
  const proto = String(r.protocol || '').toLowerCase();
  const meta = [];
  if (proto) meta.push(`<span class="badge b-primary">${proto === 'gemini' ? 'Gemini' : (proto === 'openai' ? 'OpenAI' : escHtml(r.protocol))}</span>`);
  meta.push(`<span class="badge b-dim">${r.is_stream ? '流式' : '非流'}</span>`);
  if (r.is_cache) meta.push('<span class="badge b-info">缓存命中</span>');
  if (r.bucket_id) meta.push(`<span class="badge b-dim mono" title="${escHtml(r.bucket_id)}">${escHtml(r.bucket_id)}</span>`);
  let detail = '';
  if (r.ok) {
    detail = `<div class="rec-split"><div><span class="l">输入 Token</span><span class="v">${recNum(r.prompt_tokens).toLocaleString()}</span></div><div><span class="l">输出 Token</span><span class="v">${recNum(r.completion_tokens).toLocaleString()}</span></div></div>`;
  } else {
    const msg = [r.error_type, r.error_message].filter(Boolean).join(' · ') || '请求失败，未返回详细错误信息';
    detail = `<div class="rec-err" title="${escHtml(msg)}">${escHtml(msg)}</div>`;
  }
  const [dv, du] = recDurParts(r.duration_ms);
  const foot = [];
  if (recNum(r.duration_ms) > 0) foot.push(`耗时 ${dv}${du}`);
  if (recNum(r.tps) > 0) foot.push(`${Math.round(recNum(r.tps))} t/s`);
  return `<div class="rec-row">
    <div class="rec-top">${recStatusBadge(r)}<span class="rec-model" title="${escHtml(r.model)}">${escHtml(r.model || '未知模型')}</span><span class="rec-time">${recClock(r.ts)}</span></div>
    <div class="rec-meta">${meta.join('')}</div>
    ${detail}
    ${foot.length ? `<div class="rec-foot">${foot.join(' · ')}</div>` : ''}
  </div>`;
}
function renderRecList() {
  const el = document.getElementById('recList');
  const more = document.getElementById('recMoreWrap');
  if (!el) return;
  const recs = (REC.data || recNormalize(null)).records;
  if (!recs.length) {
    el.innerHTML = `<div class="card"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无调用记录</div><div class="empty-sub">试试切换时间范围或清除筛选。</div></div></div>`;
    if (more) more.classList.add('hidden');
    return;
  }
  el.innerHTML = recGroupByDay(recs, r => r.ts).map(g =>
    `<div class="rec-day"><div class="rec-day-head"><span>${escHtml(recDayLabel(g.key))}</span><span class="cnt">${g.items.length} 条</span></div><div class="rec-group">${g.items.map(recRowHtml).join('')}</div></div>`
  ).join('');
  if (more) more.classList.toggle('hidden', recs.length < REC.limit);
}
function renderRecLottery() {
  const el = document.getElementById('recLotList');
  if (!el) return;
  const items = (REC.data || recNormalize(null)).lottery_history;
  if (!items.length) {
    el.innerHTML = `<div class="card"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无摇号流水</div><div class="empty-sub">参与摇号或获得饭票后会显示在这里。</div></div></div>`;
    return;
  }
  el.innerHTML = recGroupByDay(items, it => it.updated_at).map(g =>
    `<div class="rec-day"><div class="rec-day-head"><span>${escHtml(recDayLabel(g.key))}</span><span class="cnt">${g.items.length} 条</span></div><div class="rec-group">${g.items.map(it => {
      const st = REC_LOT_STATUS[it.status] || [escHtml(it.status || '未知'), 'b-dim'];
      const win = recNum(it.window_idx) ? `<span class="badge b-primary tnum">第 ${recNum(it.window_idx)} 锅</span>` : '<span class="badge b-primary">直发</span>';
      return `<div class="rec-row">
        <div class="rec-top">${win}<span class="rec-model" title="${escHtml(it.bucket_id)}">${escHtml(it.bucket_id || '未知模型池')}</span><span class="badge ${st[1]}">${st[0]}</span></div>
        <div class="rec-split">
          <div><span class="l">申请 / 获批</span><span class="v">${recNum(it.requested_quota)} / ${recNum(it.granted_quota)}</span></div>
          <div><span class="l">有效使用</span><span class="v">${recNum(it.used_valid)}</span></div>
          <div><span class="l">退回</span><span class="v">${recNum(it.returned_quota)}</span></div>
        </div>
        <div class="rec-foot">${escHtml(it.bjt_date || it.pt_date || '')}${recNum(it.updated_at) ? ' · 更新于 ' + recClock(it.updated_at) : ''}</div>
      </div>`;
    }).join('')}</div></div>`
  ).join('');
}
function renderRecords() {
  renderRecFilters();
  renderRecStats();
  renderRecList();
  renderRecLottery();
}

const VALID_PORTAL_PAGES = ['lottery', 'arena', 'ticket', 'connect', 'profile', 'records', 'lotlog', 'reputation'];
const PORTAL_PROFILE_ALIASES = { records: 'calls', lotlog: 'lotlog', reputation: 'reputation' };
const PROFILE_VIEW_HASH = { calls: 'records', lotlog: 'lotlog', reputation: 'reputation' };
if (typeof window.enterArenaPage !== 'function') window.enterArenaPage = function () {};
if (typeof window.leaveArenaPage !== 'function') window.leaveArenaPage = function () {};
function switchPortalPage(page, updateHash = true) {
  const requested = VALID_PORTAL_PAGES.includes(page) ? page : 'lottery';
  const sub = PORTAL_PROFILE_ALIASES[requested] || null;
  const target = sub ? 'profile' : requested;
  const prev = STATE.activePage;
  if (prev === 'arena' && target !== 'arena') { try { window.leaveArenaPage && window.leaveArenaPage(); } catch (e) {} }
  STATE.activePage = target;
  document.querySelectorAll('.p-page').forEach(el => el.classList.toggle('active', el.id === 'p-page-' + target));
  document.querySelectorAll('.p-nav-btn[data-ppage]').forEach(btn => btn.classList.toggle('active', btn.dataset.ppage === target));
  if (target === 'profile') {
    setProfileView(sub || STATE.profileView || 'calls', updateHash);
  } else if (updateHash && window.location.hash !== '#' + target) {
    try { window.history.replaceState({}, '', '#' + target); } catch {}
  }
  if (target === 'arena') { try { window.enterArenaPage && window.enterArenaPage(); } catch (e) {} }
}
function setProfileView(view, updateHash = true) {
  const v = ['calls', 'lotlog', 'reputation'].includes(view) ? view : 'calls';
  STATE.profileView = v;
  [['profSegRecords', 'calls'], ['profSegLotlog', 'lotlog'], ['profSegRep', 'reputation']].forEach(([id, key]) => {
    const b = document.getElementById(id);
    if (!b) return;
    b.classList.toggle('active', key === v);
    b.setAttribute('aria-selected', key === v ? 'true' : 'false');
  });
  const recEl = document.getElementById('p-page-records');
  const repEl = document.getElementById('p-page-reputation');
  if (recEl) recEl.classList.toggle('hidden', v === 'reputation');
  if (repEl) repEl.classList.toggle('hidden', v !== 'reputation');
  if (v === 'calls') switchRecTab('calls');
  else if (v === 'lotlog') switchRecTab('lottery');
  else if (typeof refreshLotterySilent === 'function') refreshLotterySilent();
  const hash = PROFILE_VIEW_HASH[v];
  if (updateHash && STATE.activePage === 'profile' && window.location.hash !== '#' + hash) {
    try { window.history.replaceState({}, '', '#' + hash); } catch {}
  }
}
function renderProfileCard(uname, tierName, avatarUrl) {
  const nameEl = document.getElementById('profName');
  if (nameEl) nameEl.textContent = uname || '社区成员';
  const tierEl = document.getElementById('profTierBadge');
  if (tierEl) tierEl.textContent = tierName || '默认档';
  const av = document.getElementById('profAvatar');
  if (av) {
    av.innerHTML = avatarUrl
      ? `<img src="${escHtml(avatarUrl)}" alt="" />`
      : escHtml(String(uname || '?').slice(0, 1).toUpperCase());
  }
  renderProfileRep();
}
function renderProfileRep() {
  const lot = STATE.lottery || {};
  const my = lot.my_status || {};
  const cfg = lot.config || {};
  const stacks = Number(my.penalty_stacks || 0);
  const penFactor = Number(cfg.penalty_factor ?? 0.5);
  const streak = Number(my.daily_loss_streak || 0);
  const pityMult = Number(cfg.pity_multiplier ?? 1.25);
  const el = document.getElementById('profRepSummary');
  if (el) {
    const rep = `信誉倍率 ×${Math.pow(penFactor, stacks).toFixed(2)}`;
    const pity = streak > 0 ? `连黑保底 ×${Math.pow(pityMult, streak).toFixed(2)}（${streak} 锅）` : '连黑保底 0 锅';
    el.textContent = `${rep} · ${pity}${my.application_frozen ? ' · 申领已冻结' : ''}`;
  }
  const title = my.luck_title || my.title || STATE.profileTitle || '';
  const tb = document.getElementById('profTitleBadge');
  if (tb) { tb.textContent = title; tb.classList.toggle('hidden', !title); }
}
window.setProfileTitle = function (text) {
  STATE.profileTitle = String(text || '');
  renderProfileRep();
};
window.addEventListener('hashchange', () => {
  const h = (window.location.hash || '').replace(/^#/, '');
  if (VALID_PORTAL_PAGES.includes(h)) switchPortalPage(h, false);
});
function openApplyModal() {
  const m = document.getElementById('lotApplyModal');
  if (m) {
    m.classList.add('open');
    m.scrollTop = 0;
    const box = m.querySelector('.p-modal');
    if (box) box.scrollTop = 0;
  }
  document.documentElement.classList.toggle('modal-open', !!document.querySelector('.p-modal-bg.open'));
}
function closeApplyModal() {
  const m = document.getElementById('lotApplyModal');
  if (m) m.classList.remove('open');
  document.documentElement.classList.toggle('modal-open', !!document.querySelector('.p-modal-bg.open'));
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeApplyModal();
});
function syncNavBadges() {
  try { renderProfileRep(); } catch (e) {}
  const tEl = document.getElementById('navBadgeTicket');
  const rEl = document.getElementById('navBadgeRep');
  const my = (STATE.lottery && STATE.lottery.my_status) || {};
  const actExpired = Boolean(STATE.activation && STATE.activation.required && !STATE.activation.active);
  const hasGrant = Boolean(my.active_grant);
  if (tEl) {
    if (actExpired) tEl.innerHTML = '<span class="p-nav-dot err" title="饭票待续期"></span>';
    else if (hasGrant) tEl.innerHTML = '<span class="p-nav-dot ok" title="碗里有有效饭票"></span>';
    else tEl.innerHTML = '';
  }
  const stacks = Number(my.penalty_stacks || 0);
  const frozen = Boolean(my.application_frozen);
  const pendingApp = (my.appeals || []).some(a => a.status === 'pending');
  if (rEl) {
    if (frozen) rEl.innerHTML = `<span class="badge b-err tnum" style="padding:1px 6px;font-size:0.68rem;">冻结</span>`;
    else if (stacks > 0) rEl.innerHTML = `<span class="badge b-warn tnum" style="padding:1px 6px;font-size:0.68rem;">${stacks}层</span>`;
    else if (pendingApp) rEl.innerHTML = `<span class="badge b-info" style="padding:1px 6px;font-size:0.68rem;">审中</span>`;
    else rEl.innerHTML = '';
  }
}

async function activateMealTicket() {
  const btn = document.getElementById('activateBtn');
  if (btn.disabled) return;
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = '核验身份中…';
  try {
    const r = await fetch('/api/portal/activate', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 || r.status === 403) {
      showGateView(STATE.lastGate, j.reason || j.error || 'guild_revoked', j.message || '身份复核未通过，请重新使用 Discord 登录。');
      return;
    }
    if (!r.ok || !j.ok) {
      showToast(j.message || '续期失败，请稍后重试');
      return;
    }
    STATE.activation = j.activation || STATE.activation;
    renderActivationCard();
    if (j.tier_name && STATE.lastUser) {
      STATE.lastUser.tier_name = j.tier_name;
      const uname = STATE.lastUser.global_name || STATE.lastUser.username;
      const rpm = STATE.lastQuota ? STATE.lastQuota.rpm_limit : '--';
      document.getElementById('userMeta').textContent = `${uname} · 档位 ${j.tier_name} · 限速 ${rpm} 次/分`;
    }
    showToast(j.message || '饭票续期成功！');
  } catch {
    showToast('网络错误，请稍后重试');
  } finally {
    btn.disabled = false;
    if (STATE.activation) renderActivationCard();
    else btn.textContent = prevText;
  }
}

function shortBucketTitle(name, fallbackId) {
  const raw = String(name || fallbackId || '').trim();
  return raw.replace(/\s*[\(（][^\)）]*[\)）]\s*$/g, '').trim() || raw;
}

function renderQuotaBoxes(containerId, snap) {
  const box = document.getElementById(containerId);
  if (!snap || !snap.buckets) { box.innerHTML = ''; return; }
  box.innerHTML = snap.buckets.map(b => {
    const fullTitle = b.display_name || b.id;
    const shortTitle = shortBucketTitle(b.display_name, b.id);
    const limText = b.limit < 0 ? '不限' : b.limit;
    const remNum = b.remaining < 0 ? '∞' : b.remaining;
    const pct = b.limit <= 0 ? 0 : Math.min(100, Math.round((b.used / b.limit) * 100));
    const badgeCls = (b.remaining === 0) ? 'b-err' : (pct >= 80 ? 'b-warn' : 'b-primary');
    const fillCls = (b.remaining === 0) ? 'err' : (pct >= 80 ? 'warn' : '');
    return `<div class="stat-tile">
      <div class="stat-top">
        <span class="stat-name" title="${escHtml(fullTitle)}">${escHtml(shortTitle)}</span>
        <span class="badge ${badgeCls}">剩余 ${escHtml(remNum)} 次</span>
      </div>
      <div class="muted tnum" style="font-size:0.79rem;">已用 ${escHtml(b.used)} / ${escHtml(limText)} 次</div>
      <div class="bar-track"><div class="bar-fill ${fillCls}" style="width:${pct}%"></div></div>
    </div>`;
  }).join('');
}

async function rotateKey() {
  if (!confirm('确认重置你的专属 Key？旧 Key 会立即失效，今日已用次数不变。')) return;
  try {
    const r = await fetch('/api/portal/rotate-key', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 || r.status === 403) {
      showGateView(STATE.lastGate, j.reason || j.error || 'guild_revoked', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || !j.ok) return showToast(j.message || '重置失败');
    STATE.rawKey = j.key.key_value;
    STATE.maskedKey = j.key.key_preview;
    STATE.showKey = true;
    document.getElementById('myKeyDisplay').textContent = STATE.rawKey;
    showToast('已生成新 Key，请同步更新酒馆配置');
  } catch {
    showToast('网络错误，请重试');
  }
}

function fmtMMSS(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600);
  const m = String(Math.floor((sec % 3600) / 60)).padStart(2, '0');
  const s = String(sec % 60).padStart(2, '0');
  return h > 0 ? `${String(h).padStart(2, '0')}:${m}:${s}` : `${m}:${s}`;
}

function stopLotteryPoll() {
  if (STATE.lotPollTimer) {
    clearInterval(STATE.lotPollTimer);
    STATE.lotPollTimer = null;
  }
}

function startLotteryPoll() {
  stopLotteryPoll();
  STATE.lotPollTimer = setInterval(() => {
    if (!document.hidden && !document.getElementById('portalView').classList.contains('hidden')) {
      refreshLotterySilent();
    }
  }, 6000);
}

async function refreshLotterySilent() {
  try {
    const r = await fetch('/api/portal/lottery', { cache: 'no-store' });
    if (r.status === 401) {
      const sj = await r.json().catch(() => ({}));
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (r.ok) {
      const lot = await r.json().catch(() => null);
      if (lot) renderLotteryHall(lot);
    }
  } catch {}
}

function calcWeightPreview(pool, q, lot) {
  const cfg = (lot && lot.config) || {};
  const my = (lot && lot.my_status) || {};
  const minC = Math.max(1, Number(pool.min_claim || 1));
  const alpha = Number(cfg.weight_alpha ?? 1.2);
  const mult = Number(my.user_weight_multiplier ?? 1);
  const ratio = minC / Math.max(minC, Number(q || minC));
  return Math.pow(ratio, alpha) * mult;
}

function renderLotteryClockOnly() {
  const lot = STATE.lottery;
  if (!lot || !lot.lottery_mode_enabled) return;
  const clk = document.getElementById('lotBannerClock');
  if (!clk) return;
  if (lot.current_open_window) {
    clk.textContent = fmtMMSS(STATE.lotWindowRemSec);
  } else if (lot.next_window) {
    clk.textContent = fmtCountdown(STATE.lotNextOpenSec);
  } else {
    clk.textContent = fmtCountdown(STATE.resetSec);
  }
}

function renderLotteryHall(lot) {
  STATE.lottery = lot;
  const sec = document.getElementById('lotterySection');
  const legacyQuota = document.getElementById('myQuotaSection');
  if (!lot || !lot.lottery_mode_enabled) {
    sec.classList.add('hidden');
    legacyQuota.classList.remove('hidden');
    return;
  }
  sec.classList.remove('hidden');
  legacyQuota.classList.add('hidden');

  const cfg = lot.config || {};
  const my = lot.my_status || {};
  const wins = lot.windows || [];
  const openW = lot.current_open_window || null;
  const nextW = lot.next_window || null;
  const pools = lot.pools || [];

  STATE.lotWindowRemSec = openW ? Math.max(0, Number(openW.remaining_seconds || 0)) : 0;
  STATE.lotNextOpenSec = nextW ? Math.max(0, Number(nextW.seconds_until_open || 0)) : 0;
  if (lot.reset_bjt_hm || lot.seconds_until_reset) { STATE.resetHm = getBjtResetHm(lot); syncResetHmLabels(); }
  document.getElementById('lotPtDateLabel').textContent = `北京时间 ${lot.bjt_date || fmtBjtDate(new Date())} · 6秒同步`;

  // 1) Timeline pills
  document.getElementById('lotTimeline').innerHTML = wins.map(w => {
    const cls = w.state === 'open' ? 'w-open' : (w.settled || w.state === 'settled' ? 'w-settled' : 'w-upcoming');
    const stTxt = w.state === 'open' ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/></svg>报名中' : (w.settled || w.state === 'settled' ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>已开奖' : '待开放');
    const namePrefix = w.is_bonus ? '加开锅' : `第${w.window_idx}锅`;
    const seedTip = w.server_seed ? `已公布种子: ${w.server_seed}` : (w.seed_hash ? `封印 SHA-256: ${w.seed_hash}` : '');
    return `<div class="lot-win-pill ${cls}" title="${escHtml(seedTip)}">
      <div class="lot-win-title">${escHtml(namePrefix)} · ${escHtml(w.label_bjt || '')}</div>
      <div class="lot-win-sub">${stTxt}</div>
    </div>`;
  }).join('');

  // 2) Banner
  const banner = document.getElementById('lotWindowBanner');
  banner.classList.toggle('closed', !openW);
  if (openW) {
    const wName = openW.is_bonus ? `临时加开锅 (${openW.label_bjt || ''})` : `第 ${openW.window_idx} 锅 (${openW.label_bjt || ''})`;
    document.getElementById('lotBannerTitle').textContent = `${wName} 正在接受申请 · 关窗统一摇号倒计时`;
    document.getElementById('lotBannerSub').textContent = '关窗瞬间按加权随机算法一次性开奖，申请份数越少中签权重越高';
  } else if (nextW) {
    const nName = nextW.is_bonus ? `加开锅 (${nextW.label_bjt || ''})` : `第 ${nextW.window_idx} 锅 (${nextW.label_bjt || ''})`;
    document.getElementById('lotBannerTitle').textContent = `距离 ${nName} 开锅还有`;
    document.getElementById('lotBannerSub').textContent = '上一锅未抽完余量已自动合并至下一锅，敬请准点开抢';
  } else {
    document.getElementById('lotBannerTitle').textContent = '今日 4 锅已全部开奖完毕';
    document.getElementById('lotBannerSub').textContent = `距北京时间 ${STATE.resetHm || '16:00'} 总池刷新`;
  }
  renderLotteryClockOnly();

  const metaChips = [];
  if (openW && openW.seed_hash) {
    const shortHash = String(openW.seed_hash).slice(0, 12);
    metaChips.push(`<span class="seed-pill mono" onclick="copyText('${escHtml(openW.seed_hash)}', '已复制本锅 SHA-256 种子封印')" title="本锅公平摇号种子封印 SHA-256: ${escHtml(openW.seed_hash)}"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>种子封印 ${escHtml(shortHash)}…</span>`);
  } else {
    const lastSettled = [...wins].reverse().find(w => w.server_seed);
    if (lastSettled) {
      const shortSeed = String(lastSettled.server_seed).slice(0, 12);
      metaChips.push(`<span class="seed-pill mono" onclick="copyText('${escHtml(lastSettled.server_seed)}', '已复制上锅公开种子')" title="第${lastSettled.window_idx}锅公开 server_seed: ${escHtml(lastSettled.server_seed)}"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.8-1.2"/></svg>上锅种子 ${escHtml(shortSeed)}…</span>`);
    }
  }
  const streak = Number(my.daily_loss_streak || 0);
  const pityMult = Number(cfg.pity_multiplier ?? 1.25);
  if (streak > 0) {
    metaChips.push(`<span class="badge b-ok tnum"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v4M12 17v4M3 12h4M17 12h4M6.3 6.3l2.5 2.5M15.2 15.2l2.5 2.5M6.3 17.7l2.5-2.5M15.2 8.8l2.5-2.5"/></svg>连黑保底 ×${Math.pow(pityMult, streak).toFixed(2)}（连未中 ${streak} 锅）</span>`);
  }
  const stacks = Number(my.penalty_stacks || 0);
  const penFactor = Number(cfg.penalty_factor ?? 0.5);
  if (stacks > 0) {
    metaChips.push(`<span class="badge ${stacks >= Number(cfg.freeze_stacks || 3) ? 'b-err' : 'b-warn'} tnum"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>惩罚 DEBUFF ${stacks} 层 (权重 ×${Math.pow(penFactor, stacks).toFixed(2)})</span>`);
  }
  if (my.application_frozen) {
    metaChips.push('<span class="badge b-err"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>申请窗口已冻结</span>');
  }
  document.getElementById('lotBannerMeta').innerHTML = metaChips.join('');

  // 3) Active Bowl Card (Page 2: #ticket)
  const bowlEl = document.getElementById('lotBowlCard');
  const grant = my.active_grant || null;
  if (grant) {
    const gTotal = Math.max(1, Number(grant.granted_quota || 1));
    const gRem = Math.max(0, Number(grant.remaining ?? (gTotal - Number(grant.used_valid || 0))));
    const gUsed = Math.max(0, Number(grant.used_valid || 0));
    const pct = Math.min(100, Math.round((gRem / gTotal) * 100));
    const exemptHint = grant.early_return_exempt
      ? '当前退回可并入下锅并免计浪费度'
      : '今日窗口已全部结束，此时退回不免计浪费度';
    const wastePct = Number(cfg.waste_threshold_pct ?? 40);
    const eggQ = Number(grant.easter_egg_quota || 0);
    bowlEl.className = 'bowl-card';
    bowlEl.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:center;gap:6px;flex-wrap:wrap;">
        <span class="badge b-primary">我的碗里饭票 · 第 ${escHtml(grant.window_idx)} 锅中签</span>
        ${eggQ > 0 ? `<span class="badge b-ok tnum" title="彩蛋额度免计浪费度">彩蛋免责 +${escHtml(eggQ)} 次</span>` : ''}
      </div>
      <div class="bowl-model mono" title="${escHtml(grant.display_name || grant.bucket_id)}">${escHtml(shortBucketTitle(grant.display_name, grant.bucket_id))}</div>
      <div class="bowl-num">剩余 ${escHtml(gRem)} / ${escHtml(gTotal)} 次</div>
      <div class="muted tnum" style="font-size:0.79rem;">有效调用 ${escHtml(gUsed)} 次 · 有效至北京时间 ${escHtml(STATE.resetHm || '16:00')}${grant.junk_strikes > 0 ? ` · <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>水字告警 ${grant.junk_strikes} 次` : ''}</div>
      <div class="bar-track" style="max-width:360px;"><div class="bar-fill" style="width:${pct}%"></div></div>
      <div class="bowl-warn">刷新 <code class="inline">/v1/models</code> 即可选用中签 <code class="inline">pg-*</code> 模型。日结浪费度 &gt; ${wastePct}% 或 0 使用将叠加 DEBUFF。</div>
      <div class="bowl-actions">
        <button class="btn btn-primary btn-sm" type="button" onclick="switchPortalPage('connect');copyText(document.getElementById('oaiBaseUrl').textContent, '已复制酒馆接入地址')">复制酒馆地址并接入</button>
        <button class="btn btn-tonal btn-sm" type="button" onclick="releaseLotteryGrant()">退回剩余额度</button>
      </div>
      <div class="muted" style="font-size:0.75rem;">${escHtml(exemptHint)}</div>
    `;
  } else {
    bowlEl.className = 'card';
    bowlEl.innerHTML = `<div class="empty-state">
      <div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>
      <div class="empty-title">碗里还没有中签饭票</div>
      <div class="empty-sub">前往开锅摇号大厅选择心仪的标准 pg-* 模型并调节份数，申请越少中签权重越高。</div>
      <button class="btn btn-primary btn-sm" type="button" style="margin-top:6px;" onclick="switchPortalPage('lottery')">前往开锅摇号厅</button>
    </div>`;
  }

  // 4) Reputation KPI + Penalty & Appeal Card (Page 4: #reputation)
  const repGrid = document.getElementById('repKpiGrid');
  if (repGrid) {
    const repStatus = my.application_frozen
      ? '<span style="color:var(--err);"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>申请已冻结</span>'
      : (stacks > 0 ? `<span style="color:var(--warn);"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>DEBUFF ${stacks} 层</span>` : '<span style="color:var(--ok);"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>履约良好</span>');
    const repSub = my.application_frozen
      ? '满 3 层已关闭申请，可下方申诉'
      : (stacks > 0 ? `当前权重系数 ×${Math.pow(penFactor, stacks).toFixed(2)}` : '无惩罚 DEBUFF，权重满额');
    repGrid.innerHTML = `
      <div class="rep-kpi">
        <span class="muted" style="font-size:0.76rem;">当前信誉状态</span>
        <b style="font-size:1.15rem;">${repStatus}</b>
        <span class="muted" style="font-size:0.75rem;">${repSub}</span>
      </div>
      <div class="rep-kpi">
        <span class="muted" style="font-size:0.76rem;">当前综合权重倍率</span>
        <b class="tnum" style="font-size:1.25rem;color:var(--primary-ink);">×${Number(my.user_weight_multiplier ?? 1).toFixed(2)}</b>
        <span class="muted" style="font-size:0.75rem;">保底加成 × 惩罚系数</span>
      </div>
      <div class="rep-kpi">
        <span class="muted" style="font-size:0.76rem;">今日连黑保底</span>
        <b class="tnum" style="font-size:1.25rem;">${streak > 0 ? '×' + Math.pow(pityMult, streak).toFixed(2) : '0 锅'}</b>
        <span class="muted" style="font-size:0.75rem;">${streak > 0 ? `连未中 ${streak} 锅，下锅概率提升` : '暂未触发连黑保底'}</span>
      </div>
    `;
  }

  const appealEl = document.getElementById('lotAppealCard');
  const pens = my.recent_penalties || [];
  const appeals = my.appeals || [];
  const penHtml = pens.slice(0, 6).map(p => {
    const tsStr = fmtLocalTime(p.created_at);
    const snapTxt = typeof p.snapshot === 'string' ? p.snapshot : (p.snapshot ? JSON.stringify(p.snapshot) : '');
    return `<div class="pen-item">
      <div>
        <span class="badge b-warn">${escHtml(p.reason_code || 'penalty')}</span>
        <span class="tnum" style="margin-left:6px;font-weight:600;">层数变化 ${p.delta_stacks > 0 ? '+' + p.delta_stacks : p.delta_stacks} → ${p.stacks_after} 层</span>
        ${snapTxt ? `<div class="muted mono" style="font-size:0.72rem;margin-top:3px;">${escHtml(snapTxt.slice(0, 140))}</div>` : ''}
      </div>
      <span class="muted tnum" style="font-size:0.74rem;">${escHtml(tsStr)}</span>
    </div>`;
  }).join('');
  const appHtml = appeals.slice(0, 6).map(a => {
    const stMap = {
      pending: ['b-warn', '待审核'],
      approved: ['b-ok', '已通过清零'],
      reduced: ['b-info', '已减免'],
      rejected: ['b-err', '已驳回'],
    };
    const [cls, txt] = stMap[a.status] || ['b-dim', a.status];
    return `<div class="pen-item">
      <div style="flex:1;min-width:200px;">
        <span class="badge ${cls}">${txt}</span>
        <span style="margin-left:6px;">${escHtml(a.user_reason || '')}</span>
        ${a.admin_reply ? `<div class="muted" style="font-size:0.75rem;margin-top:3px;">管理员回复：${escHtml(a.admin_reply)}</div>` : ''}
      </div>
      <span class="muted tnum" style="font-size:0.74rem;">${escHtml(fmtLocalTime(a.created_at))}</span>
    </div>`;
  }).join('');
  const hasPending = appeals.some(a => a.status === 'pending');
  const curDraft = document.getElementById('appealReasonInput') ? document.getElementById('appealReasonInput').value : STATE.appealDraft;
  appealEl.style.borderColor = (stacks > 0 || my.application_frozen) ? 'rgba(214, 54, 56, 0.28)' : 'var(--border)';
  appealEl.innerHTML = `
    <div class="kv-row" style="margin-bottom:10px;">
      <div style="font-weight:700;font-size:0.93rem;color:${(stacks > 0 || my.application_frozen) ? 'var(--err)' : 'var(--text)'};">
        ${my.application_frozen ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>申请窗口已关闭（满 ' + Number(cfg.freeze_stacks || 3) + ' 层惩罚）' : (stacks > 0 ? '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>惩罚记录与在线申诉' : '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>惩罚记录与在线申诉')}
      </div>
      <span class="badge ${my.application_frozen ? 'b-err' : (stacks > 0 ? 'b-warn' : 'b-ok')} tnum">当前 ${stacks} 层 DEBUFF</span>
    </div>
    ${my.freeze_reason ? `<div class="notice notice-err" style="margin-bottom:10px;"><span>冻结说明：${escHtml(my.freeze_reason)}</span></div>` : ''}
    ${penHtml ? `<div style="margin-bottom:12px;"><div class="muted" style="font-size:0.77rem;margin-bottom:5px;">最近惩罚记录</div>${penHtml}</div>` : ''}
    ${(stacks > 0 || my.application_frozen) ? `
      <div style="margin-bottom:12px;">
        <textarea id="appealReasonInput" rows="3" placeholder="如因误判、临时断网或特殊情况导致未用完，请如实说明理由提交管理员复核..." oninput="STATE.appealDraft=this.value">${escHtml(curDraft)}</textarea>
        <div style="display:flex;justify-content:flex-end;margin-top:8px;">
          <button class="btn btn-primary btn-sm" type="button" onclick="submitAppeal()" ${hasPending ? 'disabled' : ''}>${hasPending ? '已有待审核申诉' : '提交申诉'}</button>
        </div>
      </div>
    ` : `<div class="notice notice-ok" style="margin-bottom:10px;"><span>当前信誉满分，无需申诉。继续保持良性使用即可！</span></div>`}
    ${appHtml ? `<div><div class="muted" style="font-size:0.77rem;margin-bottom:5px;">历史申诉进度</div>${appHtml}</div>` : ''}
  `;

  // 5) 10 Standard pg-* Model Pool Grid (Default to applied or first available pool!)
  const curApp = my.current_application || null;
  if (!STATE.selectedBucketId || !pools.some(p => p.id === STATE.selectedBucketId)) {
    const firstAvail = pools.find(p => p.can_apply !== false && Number(p.window_pool_available || 0) >= Number(p.min_claim || 1) && Number(p.effective_max_claim ?? 0) >= Number(p.min_claim || 1));
    STATE.selectedBucketId = (curApp && curApp.bucket_id) || (firstAvail && firstAvail.id) || (pools[0] && pools[0].id) || '';
    const initPool = pools.find(p => p.id === STATE.selectedBucketId);
    if (initPool) {
      const rMin = Number(initPool.min_claim || 1);
      const effMax = Number(initPool.effective_max_claim ?? 0);
      const clampMax = effMax >= rMin ? effMax : Number(initPool.max_claim || rMin);
      STATE.selectedQuota = (curApp && curApp.bucket_id === initPool.id)
        ? Math.min(clampMax, Math.max(rMin, Number(curApp.requested_quota || rMin)))
        : rMin;
    }
  }

  const gridEl = document.getElementById('lotPoolsGrid');
  const hasGrant = Boolean(grant);
  const frozen = Boolean(my.application_frozen);
  if (pools.length) {
    gridEl.innerHTML = pools.map(p => {
      const ratio = Number(p.demand_ratio || 0);
      const avail = Number(p.window_pool_available || 0);
      const rMin = Number(p.min_claim || 1);
      const rMax = Number(p.max_claim || rMin);
      const effMax = Number(p.effective_max_claim ?? 0);
      const dailyTot = Number(p.daily_pool_total || 0);
      const remDaily = p.daily_pool_remaining != null ? Number(p.daily_pool_remaining) : dailyTot;
      const rollover = Number(p.rollover_from_prev || 0);
      const daySettled = p.block_reason === 'day_settled' || (!openW && !nextW);
      const upcoming = p.block_reason === 'upcoming_window' || (!openW && Boolean(nextW));
      const isApplied = Boolean(curApp && curApp.bucket_id === p.id);
      const canJoin = Boolean(openW) && !hasGrant && !frozen && avail >= rMin && effMax >= rMin && p.can_apply !== false;

      let stCls = 'b-dim', stTxt = '余量不足', ctaCls = 'b-dim', ctaHint = '本锅余量不足起申线';
      if (isApplied) {
        stCls = 'b-ok'; stTxt = '已报名'; ctaCls = 'b-ok'; ctaHint = '已报名 · 点击修改';
      } else if (canJoin) {
        stCls = ratio <= 1.0 ? 'b-ok' : (ratio <= 2.0 ? 'b-warn' : 'b-err');
        stTxt = (ratio <= 1.0 ? '充裕' : (ratio <= 2.0 ? '竞争' : '火爆')) + ' ' + ratio.toFixed(2) + 'x';
        ctaCls = 'b-primary'; ctaHint = '点击弹出申报台';
      } else if (openW && hasGrant) {
        stCls = 'b-info'; stTxt = '持票中'; ctaCls = 'b-info'; ctaHint = '持有有效饭票中';
      } else if (openW && frozen) {
        stCls = 'b-err'; stTxt = '已冻结'; ctaCls = 'b-err'; ctaHint = '申领权限冻结中';
      } else if (daySettled) {
        stCls = 'b-dim'; stTxt = '已收锅'; ctaCls = 'b-dim'; ctaHint = `${STATE.resetHm || '16:00'} 新周期刷新`;
      } else if (upcoming && avail >= rMin) {
        stCls = 'b-info'; stTxt = '待开锅'; ctaCls = 'b-info';
        ctaHint = (nextW && nextW.label_bjt) ? `${nextW.label_bjt} 开锅可申` : '等待下一锅开放';
      }

      const mainNum = daySettled ? remDaily : avail;
      const mainUnit = openW ? '次本锅可抽' : (nextW ? '次下锅可抽' : (remDaily > 0 ? '次今日余量' : '次 · 今日收锅'));
      const dailyLine = remDaily >= dailyTot
        ? `今日总上限 ${dailyTot} 次`
        : `总上限 ${dailyTot} 次 · 余 ${remDaily} 次`;
      const isSel = STATE.selectedBucketId === p.id;
      const fullTitle = p.display_name || p.id;
      const shortTitle = shortBucketTitle(p.display_name, p.id);
      return `<div class="lot-pool-card ${isSel ? 'selected' : ''} ${isApplied ? 'applied' : ''}" data-bid="${escHtml(p.id)}" onclick="selectLotteryPool(this.dataset.bid, true)">
        <div class="lot-pool-name" title="${escHtml(fullTitle)}">${escHtml(shortTitle)}</div>
        <div class="lot-pool-avail tnum">${escHtml(mainNum)} <span style="font-size:0.74rem;font-weight:500;color:var(--muted);">${mainUnit}</span></div>
        <div class="lot-pool-sub tnum" style="font-weight:600;color:var(--text);">${dailyLine}</div>
        <div class="lot-pool-tags">
          <span class="badge ${stCls}">${escHtml(stTxt)}</span>
          ${rollover > 0 && !daySettled ? `<span class="badge b-info tnum">+${escHtml(rollover)} 滚存</span>` : ''}
        </div>
        <div class="lot-pool-sub">${escHtml(p.applicants_count || 0)} 人报名 · 申领 ${escHtml(p.requested_sum || 0)} 次</div>
        <div class="lot-pool-sub">规则区间 ${escHtml(rMin)} ~ ${escHtml(rMax)} 次</div>
        <span class="badge ${ctaCls}" style="margin-top:2px;font-size:0.7rem;">${escHtml(ctaHint)}</span>
      </div>`;
    }).join('');
  } else {
    gridEl.innerHTML = `<div class="card" style="grid-column:1/-1;"><div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无开放模型池</div><div class="empty-sub">请稍后刷新查看。</div></div></div>`;
  }

  // 6) Keep modal content synced if currently open
  renderLotteryApplyBox();

  // 7) Today History & Fair Seed Verification (Page 2: #ticket)
  const hist = my.today_history || [];
  const stMap = {
    won: ['b-ok', '已中签'],
    lost: ['b-dim', '未中签'],
    cancelled: ['b-dim', '已撤回'],
    disqualified: ['b-err', '已取消资格'],
    pending: ['b-primary', '等待开奖'],
  };
  document.getElementById('lotHistoryList').innerHTML = hist.length ? hist.map(h => {
    const [cls, txt] = stMap[h.status] || ['b-dim', h.status];
    const noteStr = String(h.note || '').trim();
    const eggBadge = noteStr.includes('彩蛋')
      ? `<span class="badge b-ok" style="margin-left:6px;" title="${escHtml(noteStr)}">${escHtml(noteStr.length <= 10 ? noteStr : '彩蛋')}</span>`
      : '';
    return `<div class="pen-item" style="margin-bottom:6px;">
      <div>
        <span class="badge b-dim">第${escHtml(h.window_idx)}锅</span>
        <b class="mono" style="margin-left:6px;font-size:0.82rem;">${escHtml(shortBucketTitle(h.display_name, h.bucket_id))}</b>
        <span class="muted tnum" style="margin-left:8px;">申请 ${escHtml(h.requested_quota)} 次${h.granted_quota > 0 ? ` → 中签 ${escHtml(h.granted_quota)} 次` : ''}</span>
        ${eggBadge}
      </div>
      <span class="badge ${cls}">${txt}</span>
    </div>`;
  }).join('') : '<div class="muted" style="text-align:center;padding:8px 0;">今日暂无个人摇号记录</div>';

  const seedsEl = document.getElementById('lotSeedsList');
  if (seedsEl) {
    const settledWins = wins.filter(w => w.seed_hash || w.server_seed);
    seedsEl.innerHTML = settledWins.length ? settledWins.map(w => `
      <div class="pen-item" style="margin-bottom:6px;">
        <div style="min-width:0;flex:1;">
          <span class="badge ${w.settled ? 'b-ok' : 'b-primary'}">${w.is_bonus ? '加开锅' : '第' + w.window_idx + '锅'} · ${escHtml(w.label_bjt || '')}</span>
          ${w.seed_hash ? `<div class="muted mono" style="font-size:0.72rem;margin-top:3px;word-break:break-all;">SHA-256 封印：${escHtml(w.seed_hash)}</div>` : ''}
          ${w.server_seed ? `<div class="mono" style="font-size:0.72rem;color:var(--primary-ink);margin-top:2px;word-break:break-all;">公开 Server Seed：${escHtml(w.server_seed)}</div>` : '<div class="muted" style="font-size:0.72rem;margin-top:2px;">开奖后自动公开明文种子</div>'}
        </div>
        ${w.server_seed ? `<button class="btn btn-ghost btn-sm" type="button" onclick="copyText('${escHtml(w.server_seed)}', '已复制公开种子')">复制种子</button>` : ''}
      </div>`).join('') : '<div class="muted" style="text-align:center;padding:8px 0;">暂无本周期种子记录</div>';
  }
  syncNavBadges();
}

function selectLotteryPool(bid, openModalFlag = false) {
  const lot = STATE.lottery;
  if (!lot) return;
  const pool = (lot.pools || []).find(p => p.id === bid);
  if (!pool) return;
  STATE.selectedBucketId = bid;
  const curApp = (lot.my_status || {}).current_application;
  const ruleMin = Number(pool.min_claim || 1);
  const ruleMax = Math.max(ruleMin, Number(pool.max_claim || ruleMin));
  const avail = Number(pool.window_pool_available || 0);
  const effMax = Number(pool.effective_max_claim ?? 0);
  const hasQuota = avail >= ruleMin && effMax >= ruleMin;
  const clampMax = hasQuota ? effMax : ruleMax;
  if (curApp && curApp.bucket_id === bid) {
    STATE.selectedQuota = Math.min(clampMax, Math.max(ruleMin, Number(curApp.requested_quota || ruleMin)));
  } else {
    STATE.selectedQuota = ruleMin;
  }
  document.querySelectorAll('.lot-pool-card').forEach(el => {
    el.classList.toggle('selected', el.dataset.bid === bid);
  });
  renderLotteryApplyBox();
  if (openModalFlag) openApplyModal();
}

function updateSelectedQuota(val) {
  const lot = STATE.lottery;
  if (!lot) return;
  const pool = (lot.pools || []).find(p => p.id === STATE.selectedBucketId);
  if (!pool) return;
  const ruleMin = Number(pool.min_claim || 1);
  const avail = Number(pool.window_pool_available || 0);
  const effMax = Number(pool.effective_max_claim ?? 0);
  if (avail < ruleMin || effMax < ruleMin) return;
  const q = Math.min(effMax, Math.max(ruleMin, Math.round(Number(val) || ruleMin)));
  STATE.selectedQuota = q;
  const r = document.getElementById('lotQuotaRange');
  const qLbl = document.getElementById('lotQuotaVal');
  const wLbl = document.getElementById('lotWeightVal');
  if (r) r.value = String(q);
  if (qLbl) qLbl.textContent = `${q} 次`;
  if (wLbl) wLbl.textContent = calcWeightPreview(pool, q, lot).toFixed(4);
}

function renderLotteryApplyBox() {
  const lot = STATE.lottery;
  const box = document.getElementById('lotApplyBox');
  if (!box) return;
  if (!lot || !lot.lottery_mode_enabled) { box.innerHTML = ''; return; }
  const pool = (lot.pools || []).find(p => p.id === STATE.selectedBucketId);
  if (!pool) { box.innerHTML = ''; return; }

  const my = lot.my_status || {};
  const openW = lot.current_open_window || null;
  const curApp = my.current_application || null;
  const hasGrant = Boolean(my.active_grant);
  const frozen = Boolean(my.application_frozen);

  const ruleMin = Number(pool.min_claim || 1);
  const ruleMax = Math.max(ruleMin, Number(pool.max_claim || ruleMin));
  const avail = Number(pool.window_pool_available || 0);
  const effMax = Number(pool.effective_max_claim ?? 0);
  const nextW = lot.next_window || null;
  const daySettled = pool.block_reason === 'day_settled' || (!openW && !nextW);
  const dailyTotal = Number(pool.daily_pool_total || 0);
  const remDaily = pool.daily_pool_remaining != null ? Number(pool.daily_pool_remaining) : dailyTotal;
  const insufficient = avail < ruleMin || effMax < ruleMin;
  const fixedOnly = !insufficient && effMax === ruleMin;
  const sliderMin = ruleMin;
  const sliderMax = insufficient ? ruleMax : effMax;
  const q = insufficient ? ruleMin : Math.min(effMax, Math.max(ruleMin, Number(STATE.selectedQuota || ruleMin)));
  STATE.selectedQuota = q;
  const weight = calcWeightPreview(pool, q, lot);

  let rangeBadgeCls = 'b-primary';
  let rangeBadgeTxt = `可申区间 ${ruleMin} ~ ${effMax} 次`;
  if (daySettled) {
    rangeBadgeCls = 'b-dim';
    rangeBadgeTxt = `今日已收锅（规则 ${ruleMin} ~ ${ruleMax} 次）`;
  } else if (insufficient) {
    rangeBadgeCls = 'b-warn';
    rangeBadgeTxt = `本锅暂无可申配额（规则 ${ruleMin} ~ ${ruleMax} 次）`;
  } else if (fixedOnly) {
    rangeBadgeCls = 'b-info';
    rangeBadgeTxt = `本锅固定可申 ${ruleMin} 次（池余 ${avail} 次）`;
  }

  let disabledReason = '';
  if (STATE.maintenanceClosed) disabledReason = '技术性闭站维护中，暂不可报名';
  else if (daySettled) disabledReason = `今日四锅已收锅，北京时间 ${STATE.resetHm || '16:00'} 刷新`;
  else if (!openW) disabledReason = (nextW && nextW.label_bjt) ? `待开锅，${nextW.label_bjt} 开放申领` : '当前不在开窗期，请等待下一锅开放';
  else if (frozen) disabledReason = '申请窗口已因惩罚冻结，请先提交申诉';
  else if (hasGrant) disabledReason = '今日碗里已有饭票，每人每日仅持有一个模型';
  else if (insufficient) {
    disabledReason = dailyTotal <= 0
      ? '当前号池暂无支持该模型的在线账号'
      : `本锅余量 ${avail} 次低于起申线 ${ruleMin} 次，已自动滚存至下一锅`;
  } else if (pool.can_apply === false) {
    disabledReason = '当前暂不可申报该模型';
  }
  const winAvailTxt = openW ? `本锅可抽 ${avail} 次` : (nextW ? `下锅可抽 ${avail} 次` : `今日余 ${remDaily} 次`);
  const capSummaryTxt = `${winAvailTxt} · 总上限 ${dailyTotal} 次 · 报名 ${pool.applicants_count || 0} 人`;

  const sliderDisabled = insufficient || fixedOnly;
  const isEditing = Boolean(curApp);
  const btnText = disabledReason ? disabledReason : (isEditing ? '修改志愿并更新权重' : `报名第 ${openW.window_idx} 锅摇号`);

  box.innerHTML = `
    <div class="lot-apply-head">
      <div style="min-width:0;flex:1;">
        <div class="mono" style="font-weight:700;font-size:0.94rem;word-break:break-all;"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/></svg>${escHtml(shortBucketTitle(pool.display_name, pool.id))}</div>
        <div class="muted" style="font-size:0.78rem;margin-top:3px;">
          ${isEditing ? `当前已报名：${escHtml(shortBucketTitle(curApp.display_name, curApp.bucket_id))} ${escHtml(curApp.requested_quota)} 次（权重 ${Number(curApp.weight_preview || 0).toFixed(4)}）` : '拖动滑块调整期望申请次数，申请越少中签权重越高'}
        </div>
      </div>
      <button class="btn btn-ghost btn-sm" type="button" onclick="closeApplyModal()" title="关闭" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </div>
    <div style="margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <span class="badge ${rangeBadgeCls} tnum">${escHtml(rangeBadgeTxt)}</span>
      <span class="muted tnum" style="font-size:0.76rem;">${escHtml(capSummaryTxt)}</span>
    </div>
    <div class="lot-slider-row">
      <button class="btn btn-ghost btn-sm" type="button" onclick="updateSelectedQuota(STATE.selectedQuota - 1)" ${sliderDisabled ? 'disabled' : ''}>−</button>
      <input id="lotQuotaRange" class="lot-range" type="range" min="${sliderMin}" max="${sliderMax}" step="1" value="${q}" oninput="updateSelectedQuota(this.value)" ${sliderDisabled ? 'disabled' : ''} />
      <button class="btn btn-ghost btn-sm" type="button" onclick="updateSelectedQuota(STATE.selectedQuota + 1)" ${sliderDisabled ? 'disabled' : ''}>+</button>
    </div>
    <div class="lot-calc-strip">
      <div class="lot-calc-tile">
        <span class="lot-calc-lbl">本次申请份数</span>
        <span class="lot-calc-val" id="lotQuotaVal">${insufficient ? '--' : q + ' 次'}</span>
      </div>
      <div class="lot-calc-tile">
        <span class="lot-calc-lbl">实时中签权重系数</span>
        <span class="lot-calc-val" style="color:var(--primary-ink);" id="lotWeightVal">${insufficient ? '--' : weight.toFixed(4)}</span>
      </div>
      <div class="lot-calc-tile">
        <span class="lot-calc-lbl">个人系数（保底 × 惩罚）</span>
        <span class="lot-calc-val">×${Number(my.user_weight_multiplier ?? 1).toFixed(2)}</span>
      </div>
    </div>
    <div style="display:flex;align-items:center;justify-content:center;gap:10px;flex-wrap:wrap;">
      <button class="btn btn-primary" type="button" onclick="submitLotteryApply()" ${disabledReason ? 'disabled' : ''}>${escHtml(btnText)}</button>
      ${isEditing && openW ? '<button class="btn btn-danger btn-sm" type="button" onclick="cancelLotteryApply()">撤回本锅申请</button>' : ''}
    </div>
  `;
}

async function submitLotteryApply() {
  if (STATE.maintenanceClosed) return showToast('技术性闭站维护中，暂不可报名');
  if (!STATE.selectedBucketId) return;
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bucket_id: STATE.selectedBucketId, requested_quota: STATE.selectedQuota }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) {
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '报名失败');
    showToast(`${j.message || '志愿已提交，关窗时统一公平摇号'} · 正在进入博弈台`);
    closeApplyModal();
    if (j.lottery) renderLotteryHall(j.lottery);
    else await refreshLotterySilent();
    setTimeout(() => switchPortalPage('arena'), 450);
  } catch {
    showToast('网络错误，请重试');
  }
}

async function cancelLotteryApply() {
  if (!confirm('确认撤回本锅摇号申请？')) return;
  try {
    const r = await fetch('/api/portal/lottery/cancel', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '撤回失败');
    showToast(j.message || '已撤回本锅申请');
    closeApplyModal();
    if (j.lottery) renderLotteryHall(j.lottery);
    else await refreshLotterySilent();
  } catch {
    showToast('网络错误，请重试');
  }
}

async function releaseLotteryGrant() {
  const grant = STATE.lottery && STATE.lottery.my_status && STATE.lottery.my_status.active_grant;
  const msg = grant && grant.early_return_exempt
    ? '确认退回碗里剩余额度？退回后剩余次数将并入下一锅且本次免计浪费度，同时你的今日调用额度将清零。'
    : '今日窗口已全部结束，此时退回不免计浪费度。仍确认退回剩余额度吗？';
  if (!confirm(msg)) return;
  try {
    const r = await fetch('/api/portal/lottery/release', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '退回失败');
    showToast(j.message || '已退回剩余额度');
    if (j.lottery) renderLotteryHall(j.lottery);
    else await refreshLotterySilent();
  } catch {
    showToast('网络错误，请重试');
  }
}

async function submitAppeal() {
  const inp = document.getElementById('appealReasonInput');
  const reason = (inp ? inp.value : STATE.appealDraft || '').trim();
  if (!reason) return showToast('请先填写申诉理由');
  try {
    const r = await fetch('/api/portal/appeals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) return showToast(j.message || j.detail || '提交申诉失败');
    STATE.appealDraft = '';
    showToast(j.message || '申诉已提交，请等待管理员审核');
    await refreshLotterySilent();
  } catch {
    showToast('网络错误，请重试');
  }
}

async function logoutPortal() {
  stopLotteryPoll();
  try {
    await fetch('/auth/discord/logout', { method: 'POST', headers: { 'Accept': 'application/json' } });
  } catch {}
  showToast('已退出登录');
  await loadPortal();
}

function syncCountdownText() {
  const cd = fmtCountdown(STATE.resetSec);
  const rc = document.getElementById('resetCountdown');
  if (rc) rc.textContent = `北京时间 ${STATE.resetHm || '16:00'} 刷新 · 剩余 ${cd}`;
  const hc = document.getElementById('heroCountdown');
  if (hc) hc.textContent = cd;
}

function renderStatus(stRes) {
  if (stRes.site_title) {
    document.getElementById('siteTitle').textContent = stRes.site_title;
    const mobTitle = document.getElementById('siteTitleMob');
    if (mobTitle) mobTitle.textContent = stRes.site_title;
    document.title = stRes.site_title;
  }
  const maintClosed = Boolean(stRes.maintenance_closed);
  const maintMsg = String(stRes.maintenance_message || '').trim() || '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
  STATE.maintenanceClosed = maintClosed;
  STATE.maintenanceMessage = maintMsg;
  const pMaintBox = document.getElementById('portalMaintenanceBox');
  const pMaintMsg = document.getElementById('portalMaintenanceMsg');
  if (pMaintBox) pMaintBox.classList.toggle('hidden', !maintClosed);
  if (pMaintMsg) pMaintMsg.textContent = maintMsg;
  if (STATE.lottery) { try { renderLotteryApplyBox(); } catch {} }
  const ab = document.getElementById('announcementBox');
  if (stRes.site_announcement) {
    ab.innerHTML = `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg><span>${escHtml(stRes.site_announcement)}</span>`;
    ab.classList.remove('hidden');
  } else {
    ab.classList.add('hidden');
  }
  if (stRes.public_base_url) STATE.baseOrigin = stRes.public_base_url.replace(/\/+$/, '');
  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);

  STATE.resetSec = Number(stRes.seconds_until_reset ?? STATE.resetSec ?? 0);
  STATE.resetHm = getBjtResetHm(stRes);
  syncResetHmLabels();
  syncCountdownText();

  const poolModels = stRes.buckets || [];
  const okCount = poolModels.filter(m => m.health !== 'cooldown').length;
  const bmEl = document.getElementById('heroBucketMetric');
  if (bmEl) bmEl.textContent = `${okCount} / ${poolModels.length}`;
  const pctValues = poolModels.map(m => m.pool_remaining_pct).filter(v => v != null).map(Number);
  const ppEl = document.getElementById('heroPoolPct');
  if (ppEl) ppEl.textContent = pctValues.length
    ? Math.round(pctValues.reduce((a, b) => a + b, 0) / pctValues.length) + '%'
    : '--%';
}

async function loadPortal() {
  switchView('boot');
  const urlParams = new URLSearchParams(window.location.search);
  const urlReason = urlParams.get('reason') || '';
  const urlError = urlParams.get('error') || '';
  const loginOk = urlParams.get('login') === 'success';

  // 1) Strict Gate Handshake: only call /api/portal/me first.
  let meStatus = 0;
  let meRes = {};
  try {
    const r = await fetch('/api/portal/me', { cache: 'no-store' });
    meStatus = r.status;
    meRes = await r.json().catch(() => ({}));
  } catch {
    showGateView(STATE.lastGate, 'discord_api_error', '无法连接门户服务，请稍后刷新重试。');
    return;
  }

  // 2) HTTP 401 or not logged_in -> render full-screen Gate View in-place (never call /api/portal/status).
  if (meStatus === 401 || !meRes.logged_in || !meRes.user || !meRes.key) {
    const reason = urlReason || meRes.reason || 'unauthenticated';
    const msg = urlError || (urlReason ? REASON_MESSAGES[urlReason] : (meRes.reason && meRes.reason !== 'unauthenticated' ? meRes.message : ''));
    showGateView(meRes.gate, reason, msg);
    return;
  }

  // 3) Clean OAuth query params once inside authenticated portal.
  if (loginOk || urlReason || urlError) {
    window.history.replaceState({}, '', window.location.pathname);
    if (loginOk) showToast('欢迎回来！饭票已为你刷新');
  }

  // Populate authenticated user, key, activation, and personal quota.
  STATE.lastUser = meRes.user;
  STATE.lastQuota = meRes.quota || {};
  STATE.activation = meRes.activation || null;
  STATE.rawKey = meRes.key.key_value || '';
  STATE.maskedKey = meRes.key.key_preview || 'sk-••••••••';
  STATE.showKey = false;
  STATE.resetSec = Number((meRes.quota && meRes.quota.seconds_until_reset) || 0);
  if (meRes.quota && (meRes.quota.reset_bjt_hm || meRes.quota.seconds_until_reset)) { STATE.resetHm = getBjtResetHm(meRes.quota); syncResetHmLabels(); }

  document.getElementById('myKeyDisplay').textContent = STATE.maskedKey;
  const uname = meRes.user.global_name || meRes.user.username || '社区成员';
  const tierName = (meRes.quota && meRes.quota.tier_name) || meRes.user.tier_name || '默认档';
  const rpm = (meRes.quota && meRes.quota.rpm_limit) ?? '--';
  document.getElementById('userMeta').textContent = `${uname} · 档位 ${tierName} · 限速 ${rpm} 次/分`;
  renderProfileCard(uname, tierName, meRes.user.avatar_url);

  const avatarEl = meRes.user.avatar_url
    ? `<img class="user-avatar" src="${escHtml(meRes.user.avatar_url)}" alt="" />`
    : `<span class="user-avatar">${escHtml(String(uname).slice(0, 1).toUpperCase())}</span>`;
  document.getElementById('headerActions').innerHTML = `
    <span class="user-chip" title="${escHtml(uname)}">${avatarEl}<span class="user-chip-name">${escHtml(uname)}</span></span>
    <button class="btn btn-ghost btn-sm" type="button" onclick="logoutPortal()">退出</button>`;

  const dailyUsed = (meRes.quota && meRes.quota.daily_total_used) ?? 0;
  const lifeUsed = (meRes.quota && meRes.quota.lifetime_total_used) ?? 0;
  document.getElementById('myQuotaSummary').textContent = `今日累计 ${dailyUsed} 次 · 历史总计 ${lifeUsed} 次 · 仅 HTTP 200 计次`;
  renderQuotaBoxes('myQuotaGrid', meRes.quota);
  renderActivationCard();
  syncCountdownText();

  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);
  if (meRes.lottery) {
    renderLotteryHall(meRes.lottery);
  } else {
    renderLotteryHall(null);
  }
  switchView('portal');
  const initHash = (window.location.hash || '').replace(/^#/, '');
  switchPortalPage(VALID_PORTAL_PAGES.includes(initHash) ? initHash : 'lottery', false);
  startLotteryPoll();

  // 4) Fetch gated /api/portal/status after authentication succeeds.
  try {
    const sr = await fetch('/api/portal/status', { cache: 'no-store' });
    if (sr.status === 401) {
      const sj = await sr.json().catch(() => ({}));
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (sr.ok) {
      const stRes = await sr.json().catch(() => ({}));
      renderStatus(stRes);
    }
  } catch {
    document.getElementById('portalAlert').innerHTML = '<span>暂时无法获取模型池状态，请稍后刷新。</span>';
    document.getElementById('portalAlert').classList.remove('hidden');
  }
}

setInterval(() => {
  if (STATE.resetSec > 0) STATE.resetSec -= 1;
  syncCountdownText();
  if (STATE.lottery && STATE.lottery.lottery_mode_enabled) {
    if (STATE.lottery.current_open_window && STATE.lotWindowRemSec > 0) {
      STATE.lotWindowRemSec -= 1;
      if (STATE.lotWindowRemSec === 0) refreshLotterySilent();
    } else if (!STATE.lottery.current_open_window && STATE.lottery.next_window && STATE.lotNextOpenSec > 0) {
      STATE.lotNextOpenSec -= 1;
      if (STATE.lotNextOpenSec === 0) refreshLotterySilent();
    }
    renderLotteryClockOnly();
  }
  if (STATE.activation && STATE.activation.required && STATE.activation.active && STATE.activation.remaining_seconds > 0) {
    STATE.activation.remaining_seconds -= 1;
    if (STATE.activation.remaining_seconds === 0) {
      STATE.activation.active = false;
      renderActivationCard();
    } else if (STATE.activation.remaining_seconds % 30 === 0) {
      renderActivationCard();
    }
  }
}, 1000);

loadPortal();

/* ==================== 博弈台 (#p-page-arena) ==================== */
const ARENA_STATE = {
  timer: null,
  seq: 0,
  data: null,
  error: '',
  selectedBucket: '',
  simQuota: null,
  simServerProb: null,
  simTimer: null,
  busy: false,
  lastProb: null,
  lastDelta: 0,
  pulseDir: '',
  lastCloseAt: 0,
};
const ARENA_PROB_HIST = [];
const ARENA_EMPTY_CAT = `<div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>`;
const ARENA_ICO = {
  pulse: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
  users: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
  feed: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>',
  award: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="5"/><path d="M8.5 13 7 21l5-2.5L17 21l-1.5-8"/></svg>',
  crown: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 18 2 7l5.5 4L12 5l4.5 6L22 7l-1 11z"/></svg>',
  cloud: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17.5 19H7a4 4 0 0 1-.5-7.97A5.5 5.5 0 0 1 17 9a4 4 0 0 1 .5 10z"/></svg>',
};

function arenaNum(v, fb = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : fb;
}
function arenaFmtTime(ts) {
  if (!ts) return '--:--:--';
  const d = bjtToDate(ts);
  if (isNaN(d.getTime())) return '--:--:--';
  const p = bjtParts(d);
  return p.hour ? `${p.hour}:${p.minute}:${p.second || '00'}` : '--:--:--';
}
function arenaFmtCd(sec) {
  sec = Math.max(0, Math.floor(arenaNum(sec, 0)));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const p2 = x => String(x).padStart(2, '0');
  return h > 0 ? `${p2(h)}:${p2(m)}:${p2(s)}` : `${p2(m)}:${p2(s)}`;
}
function arenaPoolsOf(d) {
  const raw = (d && (d.pools || d.buckets)) || [];
  return Array.isArray(raw) ? raw : [];
}
function arenaBucketId(p) { return String((p && (p.bucket_id || p.bucket || p.id)) || ''); }
function arenaPoolLabel(p) { return String((p && (p.short_label || p.display_name || p.label || p.bucket_id || p.bucket)) || '未知池'); }
function arenaPoolEntries(p) {
  const raw = (p && (p.participants || p.entries || p.applicants)) || [];
  return Array.isArray(raw) ? raw : [];
}
function arenaTitleCls(title) {
  const t = String(title || '');
  if (!t) return 'neutral';
  if (/欧|连中|神抽|幸运/.test(t)) return 'lucky';
  if (/非|连黑|翻车|保底/.test(t)) return 'unlucky';
  return 'neutral';
}
function arenaAvatarHtml(item) {
  const name = String((item && (item.display_name || item.username || item.name)) || '?');
  const url = String((item && (item.avatar_url || item.avatar)) || '').trim();
  if (url && (/^https?:\/\//i.test(url) || (url.startsWith('/') && !url.startsWith('//')))) {
    return `<img class="arena-ava" src="${escHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`;
  }
  return `<span class="arena-ava" aria-hidden="true">${escHtml(name.slice(0, 1).toUpperCase())}</span>`;
}
function arenaTitlePill(title) {
  const t = String(title || '').trim();
  if (!t) return '';
  return `<span class="arena-title-pill ${arenaTitleCls(t)}">${escHtml(t)}</span>`;
}
function arenaNormProb(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(100, n));
}
function arenaSimWinProb(pool, myBaseWeight, newQuota, alpha = 1.2, runs = 250) {
  const cap = arenaNum(pool && (pool.pool_available ?? pool.available_quota ?? pool.capacity), 0);
  const q = Math.max(1, Math.round(arenaNum(newQuota, 1)));
  if (cap <= 0 || q > cap) return 0;
  const a = Math.max(0.1, arenaNum(alpha, 1.2));
  const minQ = Math.max(1, arenaNum(pool && pool.min_claim, 1));
  const others = arenaPoolEntries(pool).filter(e => !e.is_me).map(e => {
    const eq = Math.max(1, Math.round(arenaNum(e.requested_quota ?? e.quota, 1)));
    return {
      q: eq,
      w: Math.max(0.0001, arenaNum(e.weight, 0) || Math.pow(minQ / Math.max(minQ, eq), a)),
    };
  });
  const meW = Math.max(0.0001, arenaNum(myBaseWeight, 1) * Math.pow(minQ / Math.max(minQ, q), a));
  if (!others.length) return 100;
  const totalReq = others.reduce((s, x) => s + x.q, 0) + q;
  if (totalReq <= cap) return 100;
  let wins = 0;
  for (let r = 0; r < runs; r++) {
    let left = cap;
    const bag = others.map(x => ({ q: x.q, w: x.w, me: false }));
    bag.push({ q, w: meW, me: true });
    while (bag.length && left > 0) {
      let wSum = 0;
      for (let i = 0; i < bag.length; i++) wSum += bag[i].w;
      if (wSum <= 0) break;
      let pick = Math.random() * wSum;
      let idx = bag.length - 1;
      for (let i = 0; i < bag.length; i++) {
        pick -= bag[i].w;
        if (pick <= 0) { idx = i; break; }
      }
      const chosen = bag.splice(idx, 1)[0];
      if (chosen.q <= left) {
        left -= chosen.q;
        if (chosen.me) { wins++; break; }
      } else if (chosen.me) {
        break;
      }
    }
  }
  return Math.round((wins / runs) * 1000) / 10;
}
function arenaEcgSvg(hist) {
  const pts = hist.length ? hist : [0];
  const W = 360, H = 112, L = 32, R = 10, T = 10, B = 18;
  const cw = W - L - R, ch = H - T - B;
  const vals = pts.map(p => arenaNormProb(p.v));
  const minV = Math.max(0, Math.floor((Math.min(...vals) - 8) / 10) * 10);
  const maxV = Math.min(100, Math.max(minV + 20, Math.ceil((Math.max(...vals) + 8) / 10) * 10));
  const x = i => pts.length === 1 ? L + cw / 2 : L + (i / (pts.length - 1)) * cw;
  const y = v => T + (1 - (v - minV) / Math.max(1, maxV - minV)) * ch;
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(arenaNormProb(p.v)).toFixed(1)}`).join(' ');
  const lastX = x(pts.length - 1).toFixed(1);
  const lastY = y(arenaNormProb(pts[pts.length - 1].v)).toFixed(1);
  const area = pts.length > 1
    ? `${d} L${x(pts.length - 1).toFixed(1)},${(T + ch).toFixed(1)} L${x(0).toFixed(1)},${(T + ch).toFixed(1)} Z`
    : '';
  const ticks = [minV, Math.round((minV + maxV) / 2), maxV];
  let grid = '';
  ticks.forEach(t => {
    const yy = y(t).toFixed(1);
    grid += `<line x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}" stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3 4" vector-effect="non-scaling-stroke"/>`;
    grid += `<text x="${L - 5}" y="${(Number(yy) + 3).toFixed(1)}" text-anchor="end" font-size="9.5" fill="currentColor" fill-opacity="0.5">${t}%</text>`;
  });
  return `<svg class="arena-ecg-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="实时中签率波形">
    <defs>
      <linearGradient id="arenaEcgGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" style="stop-color:var(--primary);stop-opacity:0.28"/>
        <stop offset="100%" style="stop-color:var(--primary);stop-opacity:0.02"/>
      </linearGradient>
    </defs>
    ${grid}
    ${area ? `<path d="${area}" fill="url(#arenaEcgGrad)"/>` : ''}
    ${pts.length > 1 ? `<path d="${d}" fill="none" style="stroke:var(--primary)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>` : ''}
    <circle cx="${lastX}" cy="${lastY}" r="7" style="fill:var(--primary);opacity:0.18"/>
    <circle cx="${lastX}" cy="${lastY}" r="3.4" style="fill:var(--primary);stroke:var(--surface,#fff)" stroke-width="1.5"/>
  </svg>`;
}
function arenaPickActivePool(d) {
  const pools = arenaPoolsOf(d);
  if (!pools.length) return null;
  const my = (d && d.my_state) || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  if (ARENA_STATE.selectedBucket) {
    const found = pools.find(p => arenaBucketId(p) === ARENA_STATE.selectedBucket);
    if (found) return found;
  }
  if (my.applied && myBid) {
    const found = pools.find(p => arenaBucketId(p) === myBid);
    if (found) { ARENA_STATE.selectedBucket = myBid; return found; }
  }
  ARENA_STATE.selectedBucket = arenaBucketId(pools[0]);
  return pools[0];
}
function arenaMyBaseMult(d) {
  const my = (d && d.my_state) || {};
  const m = arenaNum(my.user_weight_multiplier ?? my.pity_mult ?? my.streak_mult, 0);
  if (m > 0) return m;
  const a = arenaNum(d && d.alpha, 1.2);
  const w = arenaNum(my.weight, 0);
  const q = arenaNum(my.requested_quota, 0);
  if (w > 0 && q > 0) {
    const pools = arenaPoolsOf(d);
    const myBid = String(my.bucket_id || my.bucket || '');
    const p = pools.find(x => arenaBucketId(x) === myBid) || pools[0];
    const minQ = Math.max(1, arenaNum(p && p.min_claim, 1));
    return w / Math.pow(minQ / Math.max(minQ, q), a);
  }
  return 1;
}
function arenaSchedulePoll(open) {
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  const ms = open ? 2500 : 12000;
  ARENA_STATE.timer = setInterval(() => {
    if (STATE.activePage !== 'arena') { window.leaveArenaPage(); return; }
    if (document.hidden) return;
    loadArenaData(true);
  }, ms);
}
window.enterArenaPage = function () {
  loadArenaData(false);
  arenaSchedulePoll(Boolean(ARENA_STATE.data && ARENA_STATE.data.window_open));
};
window.leaveArenaPage = function () {
  if (ARENA_STATE.timer) { clearInterval(ARENA_STATE.timer); ARENA_STATE.timer = null; }
  if (ARENA_STATE.simTimer) { clearTimeout(ARENA_STATE.simTimer); ARENA_STATE.simTimer = null; }
};
async function loadArenaData(silent = false) {
  const seq = ++ARENA_STATE.seq;
  try {
    const r = await fetch('/api/portal/lottery/arena', { cache: 'no-store' });
    if (seq !== ARENA_STATE.seq) return;
    if (r.status === 401) {
      const j = await r.json().catch(() => ({}));
      window.leaveArenaPage();
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok) {
      ARENA_STATE.error = r.status === 404 ? '博弈接口尚未就绪，稍后再来看看' : `博弈数据暂时不可用 (${r.status})`;
      if (!ARENA_STATE.data) renderArena();
      return;
    }
    const d = await r.json();
    if (seq !== ARENA_STATE.seq) return;
    const prevOpen = ARENA_STATE.data ? Boolean(ARENA_STATE.data.window_open) : null;
    ARENA_STATE.error = '';
    ARENA_STATE.data = d;
    const my = d.my_state || {};
    const titleTxt = my.title_label || my.luck_title || my.title || '';
    if (titleTxt && typeof window.setProfileTitle === 'function') window.setProfileTitle(titleTxt);
    if (d.window_open && my.applied && my.win_prob_pct != null) {
      const curP = arenaNormProb(my.win_prob_pct);
      if (ARENA_STATE.lastProb != null) {
        const diff = Math.round((curP - ARENA_STATE.lastProb) * 10) / 10;
        if (Math.abs(diff) >= 0.1) {
          ARENA_STATE.lastDelta = diff;
          ARENA_STATE.pulseDir = diff > 0 ? 'up' : 'down';
        } else {
          ARENA_STATE.pulseDir = '';
        }
      }
      ARENA_STATE.lastProb = curP;
      ARENA_PROB_HIST.push({ ts: Date.now(), v: curP });
      if (ARENA_PROB_HIST.length > 24) ARENA_PROB_HIST.shift();
    }
    const secClose = arenaNum(my.seconds_until_close ?? d.seconds_until_close, 0);
    ARENA_STATE.lastCloseAt = secClose > 0 ? Date.now() + secClose * 1000 : (d.close_at ? bjtToDate(d.close_at).getTime() : 0);
    const activePool = arenaPickActivePool(d);
    if (activePool && ARENA_STATE.simQuota == null) {
      const minQ = Math.max(1, arenaNum(activePool.min_claim, 1));
      const maxQ = Math.max(minQ, arenaNum(activePool.effective_max_claim ?? activePool.max_claim, minQ));
      const baseQ = my.applied && arenaBucketId(activePool) === String(my.bucket_id || my.bucket || '')
        ? arenaNum(my.requested_quota, minQ) : minQ;
      ARENA_STATE.simQuota = Math.max(minQ, Math.min(maxQ, Math.round(baseQ)));
    }
    if (prevOpen !== Boolean(d.window_open) && STATE.activePage === 'arena') {
      arenaSchedulePoll(Boolean(d.window_open));
    }
    renderArena();
  } catch (e) {
    if (!silent) {
      ARENA_STATE.error = '网络波动，暂未连上博弈台';
      if (!ARENA_STATE.data) renderArena();
    }
  }
}
function arenaSelectPool(bid) {
  ARENA_STATE.selectedBucket = String(bid || '');
  ARENA_STATE.simServerProb = null;
  const pool = arenaPickActivePool(ARENA_STATE.data);
  if (pool) {
    const my = (ARENA_STATE.data && ARENA_STATE.data.my_state) || {};
    const minQ = Math.max(1, arenaNum(pool.min_claim, 1));
    const maxQ = Math.max(minQ, arenaNum(pool.effective_max_claim ?? pool.max_claim, minQ));
    const baseQ = my.applied && arenaBucketId(pool) === String(my.bucket_id || my.bucket || '')
      ? arenaNum(my.requested_quota, minQ) : minQ;
    ARENA_STATE.simQuota = Math.max(minQ, Math.min(maxQ, Math.round(baseQ)));
  }
  renderArena();
}
function arenaOnSimInput(val) {
  const q = Math.max(1, Math.round(arenaNum(val, 1)));
  ARENA_STATE.simQuota = q;
  ARENA_STATE.simServerProb = null;
  arenaUpdateSimReadout();
  if (ARENA_STATE.simTimer) clearTimeout(ARENA_STATE.simTimer);
  const d = ARENA_STATE.data;
  const pool = arenaPickActivePool(d);
  if (!pool) return;
  const bid = arenaBucketId(pool);
  ARENA_STATE.simTimer = setTimeout(async () => {
    try {
      const r = await fetch(`/api/portal/lottery/arena?sim_bucket=${encodeURIComponent(bid)}&sim_quota=${encodeURIComponent(q)}`, { cache: 'no-store' });
      if (!r.ok) return;
      const j = await r.json();
      const sp = j && (j.sim_win_prob_pct ?? (j.sim && j.sim.win_prob_pct));
      if (sp != null && ARENA_STATE.simQuota === q && ARENA_STATE.selectedBucket === bid) {
        ARENA_STATE.simServerProb = arenaNormProb(sp);
        arenaUpdateSimReadout();
      }
    } catch {}
  }, 450);
}
function arenaUpdateSimReadout() {
  const el = document.querySelector('#arenaRoot [data-arena-sim="readout"]');
  const qEl = document.querySelector('#arenaRoot [data-arena-sim="quota"]');
  const d = ARENA_STATE.data;
  if (!el || !d) return;
  const my = d.my_state || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const pools = arenaPoolsOf(d);
  const simPool = my.applied ? (pools.find(p => arenaBucketId(p) === myBid) || arenaPickActivePool(d)) : arenaPickActivePool(d);
  if (!simPool) return;
  const q = Math.max(1, Math.round(arenaNum(ARENA_STATE.simQuota, simPool.min_claim || 1)));
  if (qEl) qEl.textContent = `${q} 次`;
  const est = ARENA_STATE.simServerProb != null
    ? ARENA_STATE.simServerProb
    : arenaSimWinProb(simPool, arenaMyBaseMult(d), q, arenaNum(d.alpha, 1.2), 250);
  if (my.applied && my.win_prob_pct != null && arenaBucketId(simPool) === myBid) {
    const cur = arenaNormProb(my.win_prob_pct);
    const diff = Math.round((est - cur) * 10) / 10;
    const cls = diff > 0.1 ? 'up' : (diff < -0.1 ? 'down' : '');
    const sign = diff > 0 ? '+' : '';
    el.innerHTML = `试算改申 <b>${q}</b> 次 → 预计胜率 <b>${est.toFixed(1)}%</b> ${cls ? `<span class="arena-delta ${cls}">${sign}${diff.toFixed(1)}%</span>` : ''}`;
  } else {
    el.innerHTML = `试算申领 <b>${q}</b> 次 → 预计胜率 <b>${est.toFixed(1)}%</b>`;
  }
}
async function arenaSubmitApply(bid, quota) {
  if (STATE.maintenanceClosed) return showToast('技术性闭站维护中，暂不可报名');
  if (ARENA_STATE.busy || !bid) return;
  ARENA_STATE.busy = true;
  try {
    const r = await fetch('/api/portal/lottery/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bucket_id: String(bid), requested_quota: Math.max(1, Math.round(arenaNum(quota, 1))) }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) { showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效'); return; }
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '操作失败'); return; }
    showToast(j.message || '已更新博弈投注');
    ARENA_STATE.selectedBucket = String(bid);
    ARENA_STATE.simServerProb = null;
    if (j.lottery) renderLotteryHall(j.lottery);
    await loadArenaData(false);
  } catch { showToast('网络错误，请重试'); }
  finally { ARENA_STATE.busy = false; }
}
async function arenaCancelApply() {
  if (ARENA_STATE.busy) return;
  if (!confirm('确认撤回本锅申请？撤回后可随时重选模型池。')) return;
  ARENA_STATE.busy = true;
  try {
    const r = await fetch('/api/portal/lottery/cancel', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) { showToast(j.message || j.detail || '撤回失败'); return; }
    showToast(j.message || '已撤回本锅申请');
    ARENA_STATE.lastProb = null;
    ARENA_STATE.pulseDir = '';
    ARENA_PROB_HIST.length = 0;
    if (j.lottery) renderLotteryHall(j.lottery);
    await loadArenaData(false);
  } catch { showToast('网络错误，请重试'); }
  finally { ARENA_STATE.busy = false; }
}
function arenaRenderHero(d) {
  const my = d.my_state || {};
  const pools = arenaPoolsOf(d);
  const myBid = String(my.bucket_id || my.bucket || '');
  const cdSec = ARENA_STATE.lastCloseAt > 0 ? Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000) : arenaNum(my.seconds_until_close ?? d.seconds_until_close, 0);
  const cdTxt = cdSec > 0 ? `距关窗 ${arenaFmtCd(cdSec)}` : '开窗进行中';
  if (my.applied) {
    const myPool = pools.find(p => arenaBucketId(p) === myBid) || arenaPickActivePool(d) || {};
    const poolName = my.bucket_label || my.display_name || arenaPoolLabel(myPool);
    const minQ = Math.max(1, arenaNum(myPool.min_claim, 1));
    const maxQ = Math.max(minQ, arenaNum(myPool.effective_max_claim ?? myPool.max_claim, Math.max(minQ, arenaNum(my.requested_quota, minQ))));
    const curQ = Math.max(minQ, Math.min(maxQ, Math.round(arenaNum(ARENA_STATE.simQuota ?? my.requested_quota, minQ))));
    const curP = arenaNormProb(my.win_prob_pct);
    const mult = arenaMyBaseMult(d);
    const titleTxt = my.title_label || my.luck_title || my.title || '';
    const pulseCls = ARENA_STATE.pulseDir === 'up' ? ' pulse-up' : (ARENA_STATE.pulseDir === 'down' ? ' pulse-down' : '');
    const deltaHtml = Math.abs(ARENA_STATE.lastDelta) >= 0.1
      ? `<span class="arena-delta ${ARENA_STATE.lastDelta > 0 ? 'up' : 'down'}">${ARENA_STATE.lastDelta > 0 ? '▲ +' : '▼ '}${ARENA_STATE.lastDelta.toFixed(1)}%</span>`
      : '';
    return `<div class="arena-card">
      <div class="arena-head">
        <h3 class="arena-title">${ARENA_ICO.pulse}实时胜率心电仪</h3>
        <div class="arena-meta">
          <span class="arena-live-dot">2.5s 实时</span>
          <span data-arena-cd class="tnum">${escHtml(cdTxt)}</span>
        </div>
      </div>
      <div class="arena-hero">
        <div class="arena-prob-box">
          <div class="arena-meta">
            <b>${escHtml(poolName)}</b>
            ${arenaTitlePill(titleTxt)}
          </div>
          <div class="arena-prob-row">
            <span class="arena-prob-big${pulseCls}">${curP.toFixed(1)}%</span>
            ${deltaHtml}
          </div>
          <div class="arena-kv">
            <span>申领 <b>${arenaNum(my.requested_quota, 0)}</b> 次</span>
            <span>权重 <b>${arenaNum(my.weight, 0).toFixed(3)}</b></span>
            <span>保底倍率 <b>×${mult.toFixed(2)}</b></span>
          </div>
        </div>
        <div class="arena-ecg-wrap">
          <div class="arena-ecg-top"><span>会话胜率轨迹</span><span>${ARENA_PROB_HIST.length}/24 点</span></div>
          ${arenaEcgSvg(ARENA_PROB_HIST)}
        </div>
      </div>
      <div class="arena-sim-box">
        <div class="arena-sim-head">
          <span data-arena-sim="readout">拖动滑块试算不同额度胜率</span>
          <span class="muted">当前试算 <b data-arena-sim="quota">${curQ} 次</b></span>
        </div>
        <input type="range" class="arena-sim-range" min="${minQ}" max="${maxQ}" step="1" value="${curQ}" oninput="arenaOnSimInput(this.value)" aria-label="试算申领次数" />
        <div class="arena-sim-foot">
          <span class="muted" style="font-size:0.74rem;">范围 ${minQ}–${maxQ} 次 · 本地 250 次加权模拟</span>
          <div class="arena-sim-btns">
            <button type="button" class="btn btn-primary btn-sm" onclick="arenaSubmitApply('${escHtml(myBid)}', ARENA_STATE.simQuota)">确认改额</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="arenaCancelApply()">撤单换池</button>
          </div>
        </div>
      </div>
    </div>`;
  }
  const selPool = arenaPickActivePool(d);
  const minQ = selPool ? Math.max(1, arenaNum(selPool.min_claim, 1)) : 1;
  const maxQ = selPool ? Math.max(minQ, arenaNum(selPool.effective_max_claim ?? selPool.max_claim, minQ)) : 1;
  const curQ = Math.max(minQ, Math.min(maxQ, Math.round(arenaNum(ARENA_STATE.simQuota, minQ))));
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.pulse}开窗博弈中</h3>
      <div class="arena-meta">
        <span class="arena-live-dot">2.5s 实时</span>
        <span data-arena-cd class="tnum">${escHtml(cdTxt)}</span>
      </div>
    </div>
    ${selPool ? `<div class="arena-join-grid">
      <div class="arena-sim-head">
        <span>选中 <b>${escHtml(arenaPoolLabel(selPool))}</b> · <span data-arena-sim="readout">拖动滑块预估胜率</span></span>
        <span class="muted">申领 <b data-arena-sim="quota">${curQ} 次</b></span>
      </div>
      <input type="range" class="arena-sim-range" min="${minQ}" max="${maxQ}" step="1" value="${curQ}" oninput="arenaOnSimInput(this.value)" aria-label="快捷入锅次数" />
      <div class="arena-sim-foot">
        <span class="muted" style="font-size:0.75rem;">先入锅即可实时追踪中签率波形跳动</span>
        <button type="button" class="btn btn-primary btn-sm" onclick="arenaSubmitApply('${escHtml(arenaBucketId(selPool))}', ARENA_STATE.simQuota)">入锅参战</button>
      </div>
    </div>` : `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无开放模型池</div><div class="empty-sub">请稍后刷新查看。</div></div>`}
  </div>`;
}
function arenaRenderPools(d) {
  const pools = arenaPoolsOf(d);
  const my = d.my_state || {};
  const myBid = String(my.bucket_id || my.bucket || '');
  const sel = arenaPickActivePool(d);
  const selBid = sel ? arenaBucketId(sel) : '';
  const cards = pools.map(p => {
    const bid = arenaBucketId(p);
    const avail = arenaNum(p.window_pool_available ?? p.pool_available, 0);
    const dailyTot = arenaNum(p.daily_pool_total, 0);
    const ratio = arenaNum(p.crowding_ratio ?? (avail > 0 ? arenaNum(p.total_requested, 0) / avail : 0), 0);
    const cCls = ratio < 1 ? 'safe' : (ratio <= 1.8 ? 'mid' : 'hot');
    const cLbl = ratio < 1 ? '稳中' : (ratio <= 1.8 ? '争夺' : '修罗场');
    const entryP = p.entry_prob_at_min_pct != null ? `${arenaNormProb(p.entry_prob_at_min_pct).toFixed(0)}%` : '--';
    return `<button type="button" class="arena-pool-btn${bid === selBid ? ' active' : ''}" onclick="arenaSelectPool('${escHtml(bid)}')">
      <div class="arena-pool-top">
        <span class="arena-pool-name">${escHtml(arenaPoolLabel(p))}</span>
        <span class="arena-crowd ${cCls}">${ratio.toFixed(1)}x ${cLbl}</span>
      </div>
      <div class="arena-pool-sub">
        <span>${arenaNum(p.total_requested, 0)} / ${avail}</span>
        <span>${dailyTot > 0 ? `总上限 ${dailyTot}` : `入场约 ${entryP}`}</span>
      </div>
    </button>`;
  }).join('');
  const entries = sel ? arenaPoolEntries(sel) : [];
  const switchBtn = (sel && selBid && selBid !== myBid && d.window_open)
    ? `<button type="button" class="btn btn-tonal btn-sm" onclick="arenaSubmitApply('${escHtml(selBid)}', ${Math.max(1, arenaNum(sel.min_claim, 1))})">一键转投此池</button>`
    : '';
  const roster = entries.length ? entries.map(e => {
    const pct = arenaNormProb(e.win_prob_pct);
    const name = String(e.display_name || e.username || e.name || '成员');
    const title = e.title_label || e.luck_title || e.title || e.badge || '';
    return `<div class="arena-p-row${e.is_me ? ' is-me' : ''}">
      <div class="arena-who">
        ${arenaAvatarHtml(e)}
        <div class="arena-name-col">
          <div class="arena-name-line">
            <span class="arena-name">${escHtml(name)}</span>
            ${e.is_me ? '<span class="arena-me-tag">我</span>' : ''}
            ${arenaTitlePill(title)}
          </div>
        </div>
      </div>
      <span class="arena-quota-txt">申 ${arenaNum(e.requested_quota ?? e.quota, 0)} 次</span>
      <div class="arena-bar-cell">
        <div class="arena-bar"><i style="width:${pct.toFixed(1)}%"></i></div>
        <span class="arena-pct">${pct.toFixed(1)}%</span>
      </div>
    </div>`;
  }).join('') : `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无成员报名此池</div><div class="empty-sub">现在入锅就是头筹。</div></div>`;
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.users}各池修罗场 · 参赛名单</h3>
      <div class="arena-meta">${switchBtn}<span class="muted">共 ${entries.length} 人</span></div>
    </div>
    <div class="arena-pools">${cards}</div>
    <div class="arena-roster">${roster}</div>
  </div>`;
}
function arenaRenderFeed(d) {
  const feed = Array.isArray(d && d.live_feed) ? d.live_feed.slice(0, 15) : [];
  const rows = feed.length ? feed.map(f => {
    const ts = arenaFmtTime(f.ts || f.created_at || f.time);
    const name = String(f.display_name || f.username || f.name || '');
    const title = f.title_label || f.luck_title || f.title || '';
    const act = String(f.text || f.message || f.action || '');
    const bucket = f.bucket_label ? ` · ${escHtml(f.bucket_label)}` : '';
    return `<div class="arena-feed-row">
      <span class="arena-feed-ts">${escHtml(ts)}</span>
      ${arenaTitlePill(title)}
      ${name ? `<b>${escHtml(name)}</b>` : ''}
      <span>${escHtml(act)}${bucket}</span>
    </div>`;
  }).join('') : `<div class="muted" style="font-size:0.8rem;padding:8px 0;text-align:center;">暂无最新战报</div>`;
  return `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.feed}实时战报</h3>
      <span class="muted" style="font-size:0.74rem;">北京时间</span>
    </div>
    <div class="arena-feed">${rows}</div>
  </div>`;
}
function arenaRenderSettlementAndBoards(d) {
  const st = (d && d.latest_settlement) || null;
  const stEntries = st && Array.isArray(st.entries || st.participants) ? (st.entries || st.participants) : [];
  const stTitle = st ? [st.window_label || st.label || '最近一锅', st.settled_at ? fmtBjtDateTime(st.settled_at) : (st.bjt_date || '')].filter(Boolean).join(' · ') : '';
  const stRows = stEntries.length ? stEntries.map(e => {
    const won = Boolean(e.won ?? e.is_winner);
    const prob = e.win_prob_pct != null ? arenaNormProb(e.win_prob_pct) : null;
    const rawTag = String(e.highlight_tag || e.tag || '').trim();
    const isEgg = Boolean(e.is_easter_egg) || rawTag.includes('彩蛋');
    const tag = rawTag || (isEgg ? '彩蛋' : (prob != null && won && prob < 35 ? '神抽' : (prob != null && !won && prob >= 70 ? '翻车' : '')));
    const tagCls = (tag === '神抽' || isEgg) ? 'god' : (tag === '翻车' ? 'flip' : 'lost');
    const q = arenaNum(e.granted_quota ?? e.requested_quota ?? e.quota, 0);
    return `<div class="arena-settle-row">
      <div class="arena-who">
        ${arenaAvatarHtml(e)}
        <div class="arena-name-line">
          <span class="arena-name">${escHtml(String(e.display_name || e.username || '成员'))}</span>
          ${arenaTitlePill(e.title_label || e.luck_title || e.title)}
          ${tag ? `<span class="arena-res-pill ${tagCls}">${escHtml(tag)}</span>` : ''}
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        ${prob != null ? `<span class="muted tnum" style="font-size:0.73rem;">${prob.toFixed(0)}%</span>` : ''}
        <span class="arena-res-pill ${won ? 'won' : 'lost'}">${won ? `中签 (+${q}次)` : '落榜'}</span>
      </div>
    </div>`;
  }).join('') : `<div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">暂无开奖公示</div><div class="empty-sub">下一锅开奖后将在此揭晓战果。</div></div>`;
  const settleCard = `<div class="arena-card">
    <div class="arena-head">
      <h3 class="arena-title">${ARENA_ICO.award}开锅公示</h3>
      <div class="arena-meta">
        ${!d.window_open ? '<span class="arena-live-dot closed">休锅期</span>' : ''}
        <span>${escHtml(stTitle)}</span>
      </div>
    </div>
    <div class="arena-settle-list">${stRows}</div>
  </div>`;
  const lucky = (d && (d.lucky_board || (d.leaderboards && d.leaderboards.lucky))) || [];
  const unlucky = (d && (d.unlucky_board || (d.leaderboards && d.leaderboards.unlucky))) || [];
  const renderBoard = (list, isLucky) => {
    if (!Array.isArray(list) || !list.length) return `<div class="muted" style="font-size:0.8rem;padding:10px 0;text-align:center;">暂无上榜成员</div>`;
    return `<div class="arena-lb-list">${list.slice(0, 10).map((u, idx) => {
      const rankHtml = idx === 0
        ? `<span class="arena-rank top" aria-label="第1名">${isLucky ? ARENA_ICO.crown : ARENA_ICO.cloud}</span>`
        : `<span class="arena-rank">${idx + 1}</span>`;
      const stat = isLucky
        ? `中 ${arenaNum(u.wins ?? u.win_count, 0)} 次 · 胜率 ${arenaNormProb(u.win_rate_pct ?? u.win_rate).toFixed(0)}%`
        : `黑 ${arenaNum(u.losses ?? u.loss_streak ?? u.loss_count, 0)} 次 · 保底 ×${arenaNum(u.pity_mult ?? u.streak_mult ?? 1, 1).toFixed(2)}`;
      return `<div class="arena-lb-row">
        <div class="arena-who">
          ${rankHtml}
          ${arenaAvatarHtml(u)}
          <div class="arena-name-line">
            <span class="arena-name">${escHtml(String(u.display_name || u.username || '成员'))}</span>
            ${arenaTitlePill(u.title_label || u.luck_title || u.title)}
          </div>
        </div>
        <span class="arena-lb-stat">${stat}</span>
      </div>`;
    }).join('')}</div>`;
  };
  const boards = `<div class="arena-boards">
    <div class="arena-card">
      <div class="arena-head"><h3 class="arena-title">${ARENA_ICO.award}欧皇榜</h3><span class="muted" style="font-size:0.74rem;">手气最旺</span></div>
      ${renderBoard(lucky, true)}
    </div>
    <div class="arena-card">
      <div class="arena-head"><h3 class="arena-title">${ARENA_ICO.pulse}非酋榜</h3><span class="muted" style="font-size:0.74rem;">保底蓄力</span></div>
      ${renderBoard(unlucky, false)}
    </div>
  </div>`;
  return settleCard + boards;
}
function renderArena() {
  const root = document.getElementById('arenaRoot');
  if (!root) return;
  const d = ARENA_STATE.data;
  if (!d) {
    root.innerHTML = `<div class="arena-card"><div class="empty-state">${ARENA_EMPTY_CAT}<div class="empty-title">${escHtml(ARENA_STATE.error || '正在同步博弈台...')}</div><div class="empty-sub">${ARENA_STATE.error ? '请稍后重试。' : '连接实时胜率引擎中。'}</div></div></div>`;
    return;
  }
  const open = Boolean(d.window_open);
  const b4 = arenaRenderSettlementAndBoards(d);
  const b3 = arenaRenderFeed(d);
  if (open) {
    root.innerHTML = `<div class="arena-stack">${arenaRenderHero(d)}${arenaRenderPools(d)}${b3}${b4}</div>`;
    arenaUpdateSimReadout();
  } else {
    root.innerHTML = `<div class="arena-stack">${b4}${b3}</div>`;
  }
}
setInterval(() => {
  if (STATE.activePage !== 'arena' || ARENA_STATE.lastCloseAt <= 0) return;
  const el = document.querySelector('#arenaRoot [data-arena-cd]');
  if (!el) return;
  const left = Math.max(0, (ARENA_STATE.lastCloseAt - Date.now()) / 1000);
  el.textContent = left > 0 ? `距关窗 ${arenaFmtCd(left)}` : '正在结算开奖…';
}, 1000);
</script>
</body>
</html>
"""
    .replace("__FAVICON_LINK_HTML__", FAVICON_LINK_HTML)
    .replace("__BRAND_CAT_HTML__", BRAND_CAT_HTML)
    .replace("__SLEEPY_CAT_SVG__", SLEEPY_CAT_SVG)
    .replace("__THEME_BOOT_SCRIPT__", THEME_BOOT_SCRIPT)
    .replace("__THEME_SHARED_CSS__", THEME_SHARED_CSS)
    .replace("__THEME_SWITCHER_HTML__", THEME_SWITCHER_HTML)
    .replace("__ACCENT_PICKER_HTML__", ACCENT_PICKER_HTML)
    .replace("__THEME_WIDGET_JS__", THEME_WIDGET_JS)
)
